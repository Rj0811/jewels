"""V2.1 robustness study: fixed hypotheses, development screen, one locked transfer."""
import argparse,json,sys
from pathlib import Path
from collections import Counter
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from direct_audit.run import input_features,candidate_plans,stats
from discover import FOLDS
from v2.run import make_signals
from v3.run import RULE
from v2_loss_review.run import context
from v2_combined.run import session_gate
from v2_transfer.run import raw_trade
from exit_analysis.run import load_prices,ctc_price
from delta_cost.reprice import FEE_BPS
from v21_entry_quality.run import eligible
from v21_review.run import CONTROL

DEV=('2026-07','2026-08','2026-09','2026-10','2026-11')
TRANSFER='2026-12'
FALLBACK='2026-04'
NAMES=('baseline','london','hour_opposed','range','not_extended','flow_balanced',
       'protect3','no_progress10','full5','london_protect3','target3')
MIN_MONTH=5

def feature_context(x,cf):
    c=x.close;delta=c.diff()
    out=cf.copy()
    out['efficiency']=c.diff(60).abs()/delta.abs().rolling(60,min_periods=60).sum().replace(0,np.nan)
    # Every value available at decision close; never inspect next close.
    i=np.arange(len(x));age=cf.sweep_age.fillna(0).to_numpy(dtype=int);j=np.clip(i-age,0,len(x)-1)
    out['sweep_depth']=np.where(cf.side==1,x.lo60.to_numpy()[j]-x.low.to_numpy()[j],x.high.to_numpy()[j]-x.hi60.to_numpy()[j])
    # Above long depth = previous low minus new low; short = new high minus previous high.
    return out

def allowed(name,r,t):
    if not eligible(r.flow,r.body_atr,'flow_le58'):return False
    if name in ('london','london_protect3'):return 420<=t.hour*60+t.minute<630
    if name=='hour_opposed':return bool(np.isfinite(r.hour_bias) and r.hour_bias<0)
    if name=='range':return bool(np.isfinite(r.efficiency) and r.efficiency<.25)
    if name=='not_extended':return bool(np.isfinite(r.body_atr+r.sweep_depth) and r.body_atr<=2 and 0<=r.sweep_depth<1)
    if name=='flow_balanced':return bool(r.flow>=-.10)
    return True

def exact_exit(x,tape,p,name):
    e,last,d,entry,_=p
    if abs(tape[e][0]-entry)>1e-7:raise ValueError('raw entry mismatch')
    if name not in ('protect3','london_protect3','no_progress10','target3'):
        return raw_trade(x,tape,e,last,d,entry,partial=name!='full5')
    ctc=d*(ctc_price(entry,d,FEE_BPS)-entry);stop=-5.;remain=1.;first=False;protect=False
    peak=0.;legs=[]
    target1=3. if name=='target3' else 5.
    for k in range(e,last+1):
        moves=d*(tape[k]-entry);cursor=0
        if name=='no_progress10' and k==e+10 and not first and peak<1.:
            legs.append((remain,float(moves[0]),'no_progress'));remain=0.;break
        while cursor<len(moves) and remain>1e-9:
            target=10. if first else target1
            event=(moves[cursor:]<=stop+1e-8)|(moves[cursor:]>=target-1e-8)
            if name in ('protect3','london_protect3') and not protect and not first:
                event|=moves[cursor:]>=3.-1e-8
            hits=np.flatnonzero(event);end=cursor+int(hits[0])+1 if len(hits) else len(moves)
            peak=max(peak,float(moves[cursor:end].max()))
            if not len(hits):break
            ix=end-1;move=float(moves[ix])
            if move<=stop+1e-8:
                legs.append((remain,move,'ctc' if first else ('early_ctc' if protect else 'stop')));remain=0.;break
            if move>=target-1e-8:
                if not first:
                    first=True;qty=1. if name=='target3' else .7
                    legs.append((qty,target1,'tp1'));remain-=qty;stop=ctc
                else:legs.append((remain,10.,'tp2'));remain=0.
            else:protect=True;stop=ctc
            cursor=ix+1
        if remain<=1e-9:break
        if k==last:legs.append((remain,float(moves[-1]),'timeout'));remain=0.
    gross=sum(q*m for q,m,_ in legs)
    return dict(entry_index=e,exit_index=k,entry_time=x.index[e].isoformat(),exit_minute=x.index[k].isoformat(),side=d,entry=entry,exit=entry+d*gross,initial_stop=entry-d*5,risk=5.,tp1=first,tp2=any(r=='tp2' for _,_,r in legs),reason=legs[-1][-1],ambiguous=False,legs=json.dumps(legs))

def replay(x,tape,gate,cf,name):
    busy=0;rows=[];counts=Counter()
    for i,p,reason,res in gate:
        if not allowed(name,cf.iloc[i],x.index[i+1]):counts['filtered']+=1;continue
        if i<busy:counts['blocked']+=1;continue
        if p is None:busy=res;counts[reason]+=1;continue
        q=exact_exit(x,tape,p,name);busy=q['exit_index'];rows.append(q);counts['filled']+=1
    return pd.DataFrame(rows),dict(counts)

def verify(x,tape):
    cols=x[['open','high','low','close']].to_numpy()
    bad=[k for k,q in tape.items() if not np.allclose([q[0],q.max(),q.min(),q[-1]],cols[k],rtol=0,atol=1e-7)]
    if bad:raise ValueError(f'OHLC mismatch {len(bad)}/{len(tape)} candidate minutes, first: {bad[:3]}')

def audit(root,month,out,names):
    x=input_features(root,month);sig=make_signals(x)[RULE];cf=feature_context(x,context(x,sig))
    folds=FOLDS if month=='2026-11' else {'full_month':(month+'-01',(pd.Timestamp(month+'-01')+pd.offsets.MonthBegin(1)).strftime('%Y-%m-%d'))}
    gates={f:session_gate(x,candidate_plans(x,sig,cf,*bounds)[1]) for f,bounds in folds.items()}
    needed={k for gate in gates.values() for _,p,_,_ in gate if p for k in range(p[0],p[1]+1)}
    try:
        tape,coverage=load_prices(root,x,needed);verify(x,tape)
    except ValueError as ex:
        if month==TRANSFER and str(ex)=='missing required tape':
            (out/f'{month}_integrity_failure.json').write_text(json.dumps({'month':month,'error':str(ex),'no_outcomes_evaluated':True}))
            raise SystemExit(3) from ex
        raise
    coverage['verified_ohlc_minutes']=len(tape)
    rows={n:[] for n in names};result={'month':month,'coverage':coverage,'folds':{},'full':{}}
    for f,gate in gates.items():
        result['folds'][f]={}
        for n in names:
            t,c=replay(x,tape,gate,cf,n);t['fold']=f;rows[n].append(t);result['folds'][f][n]=dict(**stats(t),schedule=c)
    for n,rr in rows.items():
        t=pd.concat(rr,ignore_index=True);t.to_csv(out/f'{month}_{n}.csv',index=False);result['full'][n]=stats(t)
        print(month,n,result['full'][n]['costs']['1.18'],flush=True)
    old={'2026-07':(19,-74.254),**{m:(r[2],r[3]) for m,r in CONTROL.items()}}
    if month in old:
        a=result['full']['baseline']['costs']['1.18'];nt,net=old[month]
        if a['trades']!=nt or abs(a['net_points']-net)>.005:raise ValueError(f'published baseline mismatch {month} {a}')
    (out/f'{month}_summary.json').write_text(json.dumps(result,indent=2,allow_nan=False))

def lock(out):
    data={m:json.loads((out/f'{m}_summary.json').read_text())['full'] for m in DEV}
    ranking=[]
    for n in NAMES:
        ms={m:data[m][n]['costs']['1.18'] for m in DEV};stress={m:data[m][n]['costs']['1.5'] for m in DEV}
        adequate=all(a['trades']>=MIN_MONTH for a in ms.values())
        passes=adequate and all(a['net_points']>0 for a in ms.values()) and sum(a['net_points'] for a in stress.values())>0
        score=min(a['mean_net'] if a['mean_net'] is not None else -1e9 for a in ms.values())
        ranking.append(dict(name=n,adequate=adequate,passes=passes,worst_mean=score,net=round(sum(a['net_points'] for a in ms.values()),3),months=ms))
    rank=sorted(ranking,key=lambda r:(r['passes'],r['adequate'],r['worst_mean'],r['net']),reverse=True)
    pick=rank[0]
    result=dict(locked=pick['name'],passed_development=pick['passes'],ranking=rank,transfer_month=TRANSFER,promotion_allowed=False)
    (out/'locked_selection.json').write_text(json.dumps(result,indent=2,allow_nan=False));print(json.dumps(result,indent=2))

def fallback(out):
    failure=json.loads((out/f'{TRANSFER}_integrity_failure.json').read_text())
    if failure.get('error')!='missing required tape' or not failure.get('no_outcomes_evaluated'):raise ValueError('fallback requires prior integrity failure')
    p=out/'locked_selection.json';selection=json.loads(p.read_text())
    selection['transfer_month']=FALLBACK;selection['excluded_transfer']=failure
    p.write_text(json.dumps(selection,indent=2,allow_nan=False))

def finish(out):
    selection=json.loads((out/'locked_selection.json').read_text());n=selection['locked'];transfer=selection['transfer_month']
    p=json.loads((out/f'{transfer}_summary.json').read_text())
    selection['transfer']=p['full']
    for name in set(('baseline',n)):
        t=pd.concat([pd.read_csv(out/f'{m}_{name}.csv') for m in sorted((*DEV,transfer))],ignore_index=True)
        selection.setdefault('six_month',{})[name]=stats(t)
    selection['promotion_allowed']=False
    (out/'final_summary.json').write_text(json.dumps(selection,indent=2,allow_nan=False))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--month',choices=(*DEV,TRANSFER,FALLBACK));p.add_argument('--data',type=Path);p.add_argument('--out',type=Path,required=True);p.add_argument('--lock',action='store_true');p.add_argument('--finish',action='store_true');p.add_argument('--fallback',action='store_true');a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    if a.lock:lock(a.out)
    elif a.finish:finish(a.out)
    elif a.fallback:fallback(a.out)
    elif a.month and a.data:
        if a.month in (TRANSFER,FALLBACK):
            locked=json.loads((a.out/'locked_selection.json').read_text())
            if a.month!=locked['transfer_month']:p.error('month not locked for evaluation')
            n=locked['locked'];names=tuple(dict.fromkeys(('baseline',n)))
        else:names=NAMES
        audit(a.data,a.month,a.out,names)
    else:p.error('provide data/month, --lock or --finish')
