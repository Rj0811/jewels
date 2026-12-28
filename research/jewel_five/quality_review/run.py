"""November V2 displacement quality, prior regime and payoff/cost audit."""
import argparse,json,sys
from pathlib import Path
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from discover import features,FOLDS
from v2.run import make_signals,market_structure
from v3.run import Config,plans,metrics,RULE
from regime_router.run import classify_regime
from exit_analysis.run import load_prices
from v2_loss_review.run import context

def quality(x,sig):
    cf=context(x,sig)
    # Regime at the close BEFORE the displacement candle, not classified
    # using the breakout itself. Directional strength measured at signal close.
    r=classify_regime(x).shift(1)
    a=x.atr.shift()
    prev_extreme=np.where(sig==1,x.high.shift().rolling(5).max(),x.low.shift().rolling(5).min())
    cf['penetration']=sig*(x.close-prev_extreme)/a
    cf['route']=r.route
    cf['prior_trend_aligned']=((sig==1)&r.bull.eq(True))|((sig==-1)&r.bear.eq(True))
    cf['prior_efficiency']=r.efficiency
    return cf

def filters(q):
    b=q.body_atr
    return {'all':np.ones(len(q),bool),'moderate_body':b.between(.8,1.5,inclusive='left'),
        'strong_body':b.between(1.5,2.5,inclusive='left'),'extended_body':b>=2.5,
        'clean_close':q.wick_ratio<=.25,'penetration_half_atr':q.penetration>=.5,
        'prior_trend':q.route.eq('trend'),'prior_range':q.route.eq('range'),
        'prior_breakout':q.route.eq('breakout'),'prior_transition':q.route.eq('reversal'),
        'prior_aligned_trend':q.prior_trend_aligned,
        'strong_clean':(b>=1.5)&(b<2.5)&(q.wick_ratio<=.25),
        'not_range':q.route.isin(['trend','breakout','reversal'])}

def execute(x,p,target,tape):
    e,last,d,entry,stop=p
    if not np.isclose(tape[e][0],entry,rtol=0,atol=1e-7):
        raise ValueError('entry mismatch')
    for k in range(e,last+1):
        moves=d*(tape[k]-entry)
        hits=np.flatnonzero((moves<=-5+1e-8)|(moves>=target-1e-8))
        if len(hits):
            m=float(moves[hits[0]])
            reason='stop' if m<=-5+1e-8 else 'tp1'
            move=m if reason=='stop' else target
            break
        if k==last:move=float(moves[-1]);reason='timeout'
    return dict(entry_index=e,exit_index=k,entry_time=x.index[e].isoformat(),exit_minute=x.index[k].isoformat(),
        side=d,entry=entry,exit=entry+d*move,initial_stop=stop,risk=5.,tp1=reason=='tp1',tp2=False,
        reason=reason,ambiguous=False)

def replay(x,ps,mask,target,tape,q):
    rows=[];next_entry=0
    for p in ps:
        e=p[0]
        if e<next_entry or not mask[e-1]:continue
        t=execute(x,p,target,tape)
        t.update(body_atr=q.body_atr.iloc[e-1],route=q.route.iloc[e-1],penetration=q.penetration.iloc[e-1])
        rows.append(t);next_entry=t['exit_index']+1
    return pd.DataFrame(rows)

def cost_curve(t):
    curve={str(b):metrics(t,b) for b in (0,.5,1,2,4)}
    if len(t):
        g=(t.side*(t.exit-t.entry)).sum()
        volume=(t.entry+t.exit).sum()
        be=round(float(10000*g/volume),4)
    else:be=None
    return dict(costs=curve,break_even_bps_per_side=be)

def slices(t):
    out={}
    if not len(t):return out
    for k,mask in {
        'body_0.8_to_1.5':t.body_atr.between(.8,1.5,inclusive='left'),
        'body_1.5_to_2.5':t.body_atr.between(1.5,2.5,inclusive='left'),
        'body_2.5_plus':t.body_atr>=2.5,
        **{'prior_'+r:t.route.eq(r) for r in ('trend','range','breakout','reversal','unknown')}
    }.items():out[k]=cost_curve(t[mask])
    return out

def main():
    p=argparse.ArgumentParser();p.add_argument('--data',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    x=features(a.data)
    if len(x)!=43200 or str(x.index[0].date())!='2026-11-01' or str(x.index[-1].date())!='2026-11-30':raise ValueError('November 2026 only')
    sig=make_signals(x)[RULE];st=market_structure(x);q=quality(x,sig)
    masks={k:np.asarray(v,bool) for k,v in filters(q).items()}
    ps={f:list(plans(x,sig,f,Config('fixed5','full5','all'),st)) for f in FOLDS}
    needed={k for block in ps.values() for e,last,*_ in block for k in range(e,last+1)}
    print('required minutes',len(needed),flush=True)
    tape,checks=load_prices(a.data,x,needed)
    print('raw coverage',checks,flush=True)
    # Finite preset hypotheses, no target optimization against final-period results.
    candidates=[(name,5.) for name in masks]+[('all',7.5),('all',10.)]
    def evaluate(name,target,f):
        return replay(x,ps[f],masks[name],target,tape,q)
    dev=[]
    for name,target in candidates:
        z=dict(filter=name,target=target)
        for f in ('discovery','validation'):
            z[f]=cost_curve(evaluate(name,target,f))
        dev.append(z)
    enough=[z for z in dev if min(z[f]['costs']['2']['trades'] for f in ('discovery','validation'))>=20]
    eligible=[z for z in enough if min(z[f]['costs']['2']['mean_net'] for f in ('discovery','validation'))>0]
    winner=max(eligible or enough,key=lambda z:min(z[f]['costs']['2']['mean_net'] for f in ('discovery','validation')))
    (a.out/'development.json').write_text(json.dumps(dev,indent=2))
    # Final observation only for predeclared controls and development-selected diagnostic.
    comps=list(dict.fromkeys([('all',5.),('strong_body',5.),('prior_range',5.),('not_range',5.),
         ('all',7.5),('all',10.),(winner['filter'],winner['target'])]))
    result={};baseline=[]
    for name,target in comps:
        key=f'{name}_tp{target:g}';result[key]={}
        for f in FOLDS:
            t=evaluate(name,target,f);result[key][f]=cost_curve(t)
            t.to_csv(a.out/f'{f}_{key}.csv',index=False)
            if name=='all' and target==5:baseline.append(t)
    attr=slices(pd.concat(baseline,ignore_index=True))
    summary=dict(checks=checks,candidates=len(candidates),eligible_count=len(eligible),selection=winner,
        comparison=result,baseline_attribution=attr,promotion_allowed=False,
        limitations=['November reused, not unseen holdout','Raw trade prints, next-open entry, fixed 5-point stop, 60-minute horizon, UTC weekdays, no overlap',
          'Target touch proxy; no bid/ask, queue, latency, funding or impact. Costs hypothetical.',
          'Attribution bins describe executed baseline trades, not standalone strategy results. Prior regime excludes signal candle.'])
    (a.out/'summary.json').write_text(json.dumps(summary,indent=2))
    print('selection',winner['filter'],winner['target'],'eligible',len(eligible),flush=True)
    for k,z in result.items():print(k,z['holdout']['costs']['2'],flush=True)

if __name__=='__main__':main()
