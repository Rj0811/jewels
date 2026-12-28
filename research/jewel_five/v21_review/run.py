"""Frozen V2.1 A diagnostics: misses, stop paths, regimes, untouched July."""
import argparse,json,sys
from collections import Counter
from pathlib import Path
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from direct_audit.run import input_features,candidate_plans,stats as pnl_stats
from discover import FOLDS
from v2.run import make_signals
from v3.run import RULE
from v2_loss_review.run import context
from v2_combined.run import session_gate
from v2_transfer.run import replay_partial,raw_trade
from v2_forensics.run import entry_context,stopped_path,stats,masks
from v21_entry_quality.run import eligible,gate_schedule
from exit_analysis.run import load_prices
from delta_cost.reprice import FEE_BPS

MONTHS=('2026-07','2026-08','2026-09','2026-10','2026-11')
CONTROL={'2026-08':(31,-65.967,15,-16.134),'2026-09':(24,-42.244,11,3.480),
         '2026-10':(50,-40.960,26,24.717),'2026-11':(39,16.329,27,11.047)}

def classify(x,tape,gate,cf):
    """Exact A scheduler; independent outcome for every otherwise valid plan.
    Rejected/blocked outcomes may overlap; never sum as a realizable equity curve."""
    busy=0;rows=[];counts=Counter()
    for i,p,reason,res in gate:
        allowed=eligible(cf.flow.iloc[i],cf.body_atr.iloc[i],'flow_le58')
        free=i>=busy
        if p is None:
            if allowed and free:busy=res
            counts['invalid_plan']+=1
            continue
        e,last,d,entry,_=p
        if abs(tape[e][0]-entry)>1e-7:raise ValueError('raw entry mismatch')
        q=raw_trade(x,tape,e,last,d,entry,partial=True)
        label=('taken' if free else 'blocked_allowed') if allowed else ('flow_rejected_free' if free else 'flow_rejected_busy')
        if label=='taken':busy=q['exit_index']
        q['disposition']=label
        rows.append(q);counts[label]+=1
    return pd.DataFrame(rows),dict(counts)

def stop_paths(t,tape):
    t=t.copy()
    for col in ('anchor_breached_at_stop','recovery_tp1','recovery_entry'):
        t[col]=pd.Series(pd.NA,index=t.index,dtype='boolean')
    for col in ('stop_offset','stop_move','mfe','mae','horizon_mae'):t[col]=np.nan
    for ix,r in t[t.reason=='stop'].iterrows():
        e=int(r.entry_index);arrays=[r.side*(tape[k]-r.entry) for k in range(e,e+60)]
        p=stopped_path(np.concatenate(arrays),-r.entry_distance)
        stop_minute=e+int(np.searchsorted(np.cumsum([len(a) for a in arrays]),p['stop_offset'],side='right'))
        if stop_minute!=r.exit_index or abs(p['stop_move']-r.gross)>1e-7:raise ValueError('first stop mismatch')
        for col,val in p.items():t.loc[ix,col]=val
    return t

def regime_context(x,t):
    # Strictly before the decision candle; no outcomes/future values.
    c=x.close.shift()
    travel=c.diff().abs().rolling(60).sum()
    efficiency=(c-c.shift(60)).abs()/travel.replace(0,np.nan)
    prior=x.atr.shift()
    relative=prior/prior.rolling(1440,min_periods=1440).median().replace(0,np.nan)
    i=t.entry_index.to_numpy(dtype=int)-1
    t=t.copy();t['efficiency60']=efficiency.iloc[i].to_numpy();t['relative_atr']=relative.iloc[i].to_numpy()
    return t

def path_stats(t):
    s=t[t.reason=='stop']
    return dict(stops=len(s),mfe_lt1=int((s.mfe<1).sum()),mfe_ge1=int((s.mfe>=1).sum()),
        mfe_ge2=int((s.mfe>=2).sum()),mfe_ge3=int((s.mfe>=3).sum()),mfe_ge4=int((s.mfe>=4).sum()),
        within_5min=int((s.minutes<=5).sum()),recovery_tp1=int(s.recovery_tp1.eq(True).sum()),
        recovery_entry=int(s.recovery_entry.eq(True).sum()),median_mfe=round(float(s.mfe.median()),3) if len(s) else None,
        median_horizon_mae=round(float(s.horizon_mae.median()),3) if len(s) else None)

def descript(t):
    a=stats(t);a.update(winners=int((t.net>0).sum()),tp1=int(t.tp1.sum()),tp2=int(t.tp2.sum()))
    return a

def audit(root,month,out):
    x=input_features(root,month);sig=make_signals(x)[RULE];cf=context(x,sig)
    folds=FOLDS if month=='2026-11' else {'full_month':(month+'-01',(pd.Timestamp(month+'-01')+pd.offsets.MonthBegin(1)).strftime('%Y-%m-%d'))}
    gs={f:session_gate(x,candidate_plans(x,sig,cf,*bounds)[1]) for f,bounds in folds.items()}
    needed={k for gate in gs.values() for _,p,_,_ in gate if p for k in range(p[0],p[1]+1)}
    tape,meta=load_prices(root,x,needed)
    actual=[];controls=[];opps=[];counts={}
    for f,gate in gs.items():
        a,_=replay_partial(x,tape,gate_schedule(gate,cf,'flow_le58'))
        b,_=replay_partial(x,tape,gate)
        o,cnt=classify(x,tape,gate,cf)
        # Independently verify classifier exactly reproduces unchanged scheduler.
        z=o[o.disposition=='taken']
        if list(z.entry_index)!=list(a.entry_index) or list(z.reason)!=list(a.reason) or not np.allclose(z.exit,a.exit):
            raise ValueError('scheduler mismatch')
        for t,sink in ((a,actual),(b,controls),(o,opps)):
            t=regime_context(x,entry_context(x,cf,t));t['fold']=f;t['month']=month;sink.append(t)
        counts[f]=cnt
    a=stop_paths(pd.concat(actual,ignore_index=True),tape)
    b=pd.concat(controls,ignore_index=True);o=pd.concat(opps,ignore_index=True)
    abase=set(a.entry_index);bbase=set(b.entry_index)
    b['comparison']=np.where(b.entry_index.isin(abase),'shared','omitted')
    a['comparison']=np.where(a.entry_index.isin(bbase),'shared','new')
    o['control_taken']=o.entry_index.isin(bbase)
    if month in CONTROL:
        nb,pb,na,pa=CONTROL[month]
        if len(a)!=na or len(b)!=nb or abs(a.net.sum()-pa)>.005 or abs(b.net.sum()-pb)>.005:raise ValueError('prior replay mismatch')
    for n,t in [('actual',a),('control',b),('opportunities',o)]:t.to_csv(out/f'{month}_{n}.csv',index=False)
    summary=dict(month=month,role='untouched_earlier_transfer' if month=='2026-07' else 'previously_inspected',
       coverage=meta,control=pnl_stats(b),actual=pnl_stats(a),stop_path=path_stats(a),counts=counts)
    (out/f'{month}_summary.json').write_text(json.dumps(summary,indent=2,allow_nan=False))
    print(month,summary['actual']['costs']['1.18'],summary['stop_path'],flush=True)
    return summary

def aggregate(out):
    frames={n:pd.concat([pd.read_csv(out/f'{m}_{n}.csv') for m in MONTHS],ignore_index=True) for n in ('actual','control','opportunities')}
    a,b,o=(frames[n] for n in ('actual','control','opportunities'))
    report={}
    for label,months in [('reviewed',MONTHS[1:]),('transfer',MONTHS[:1]),('all',MONTHS)]:
        q,r,s=(z[z.month.isin(months)].copy() for z in (a,b,o))
        regime={'ER >=0.25':q.efficiency60>=.25,'ER <0.25':q.efficiency60<.25,
            'ATR >= prior daily median':q.relative_atr>=1,'ATR < prior daily median':q.relative_atr<1,
            'ATR unavailable':q.relative_atr.isna(),**masks(q)}
        omitted=r[r.comparison=='omitted'].merge(s[['month','entry_index','disposition']],on=['month','entry_index'],validate='one_to_one')
        groups={k:{'all':descript(q[v]),**{m:descript(q[v&(q.month==m)]) for m in months}} for k,v in regime.items()}
        report[label]=dict(control=pnl_stats(r),actual=pnl_stats(q),path=path_stats(q),
           by_month={m:dict(actual=descript(q[q.month==m]),path=path_stats(q[q.month==m])) for m in months},
           matched=dict(omitted=descript(omitted),new=descript(q[q.comparison=='new']),
              omitted_reasons={k:descript(g) for k,g in omitted.groupby('disposition')}),
           opportunities={k:descript(g) for k,g in s.groupby('disposition')},
           regimes=groups,exits={k:descript(g) for k,g in q.groupby('reason')})
    report['limitations']=['July locked before examining outcomes; earlier transfer not forward validation. No thresholds selected or changed.',
       'Independent opportunity outcomes can overlap; only actual/control schedule totals are realizable under the replay assumptions.',
       'Binance raw prints, Delta fee assumption 1.18 bps/side; no spread, slippage, queue, funding, latency or impact beyond modeled stop crossing.',
       'Regime splits are descriptive, not causal evidence; missing warmup values are not imputed.']
    (out/'pooled_summary.json').write_text(json.dumps(report,indent=2,allow_nan=False))

def main():
    p=argparse.ArgumentParser();p.add_argument('--data',type=Path);p.add_argument('--month',choices=MONTHS)
    p.add_argument('--out',type=Path,required=True);p.add_argument('--aggregate',action='store_true');a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    if a.aggregate:aggregate(a.out)
    elif a.data and a.month:audit(a.data,a.month,a.out)
    else:p.error('provide data and month or --aggregate')
if __name__=='__main__':main()
