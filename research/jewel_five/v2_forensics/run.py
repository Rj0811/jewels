"""Descriptive forensic audit of frozen combined V2; no parameter selection."""
import argparse,json,sys
from pathlib import Path
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from direct_audit.run import input_features,candidate_plans
from discover import FOLDS
from v2.run import make_signals
from v3.run import RULE
from v2_loss_review.run import context
from v2_combined.run import session_gate
from v2_transfer.run import replay_partial
from session_sweep.run import session
from exit_analysis.run import load_prices
from delta_cost.reprice import FEE_BPS

MONTHS=('2026-09','2026-10','2026-11')
CONTROL={'2026-09':(24,-42.244),'2026-10':(50,-40.960),'2026-11':(39,16.329)}

def entry_context(x,cf,t):
    e=t.entry_index.to_numpy(dtype=int); i=e-1; d=t.side.to_numpy()
    c=x.close; h=x.high; l=x.low
    ema=c.resample('15min',label='right',closed='left').last().ewm(span=50,adjust=False,min_periods=50).mean()
    ema=ema.reindex(x.index+pd.Timedelta(minutes=1),method='ffill').set_axis(x.index)
    z=cf.iloc[i].reset_index(drop=True)
    age=z.sweep_age.to_numpy(dtype=int); j=i-age
    t=t.copy()
    t['signal_time']=x.index[i]
    t['sweep_time']=x.index[j]
    for k in ('sweep_age','anchor','hour_bias','body_atr','flow','volume_ratio','wick_ratio','pivot_break'):
        t[k]=z[k].to_numpy()
    t['m15_bias']=d*(c.iloc[i].to_numpy()-ema.iloc[i].to_numpy())
    t['atr_prior']=x.atr.shift().iloc[i].to_numpy()
    t['sweep_depth']=np.where(d==1,x.lo60.iloc[j].to_numpy()-l.iloc[j].to_numpy(),h.iloc[j].to_numpy()-x.hi60.iloc[j].to_numpy())
    t['entry_distance']=d*(t.entry-t.anchor)
    t['room60']=np.where(d==1,x.hi60.iloc[i].to_numpy()-t.entry,t.entry-x.lo60.iloc[i].to_numpy())
    t['session']=[session(x.index[k]) for k in e]
    t['gross']=d*(t.exit-t.entry)
    t['net']=t.gross-FEE_BPS*(t.entry+t.exit)/10000
    t['minutes']=t.exit_index-t.entry_index+1
    if not np.all((t.entry_distance>0)&(t.entry_distance<=5)&(z.sweep_distance>0)&(z.sweep_distance<=5)):
        raise ValueError('gate mismatch')
    if not np.allclose(x.open.iloc[e],t.entry):raise ValueError('entry mismatch')
    return t

def stopped_path(moves,anchor_move):
    """Return excursions only through first stop, then subsequent raw prints.
    +5 recovery after stop is a hindsight diagnostic, not a proposed wider stop."""
    hits=np.flatnonzero(moves<=-5+1e-8)
    if not len(hits):raise ValueError('no initial stop')
    k=int(hits[0]); before=moves[:k+1]; after=moves[k+1:]
    if np.max(before)>=5-1e-8:raise ValueError('TP1 before stop')
    return dict(stop_offset=k,stop_move=float(moves[k]),mfe=float(max(0,before.max())),
        mae=float(-min(0,before.min())),anchor_breached_at_stop=bool(moves[k]<=anchor_move+1e-8),
        recovery_tp1=bool(np.any(after>=5-1e-8)),recovery_entry=bool(np.any(after>=-1e-8)),
        horizon_mae=float(-min(0,moves.min())))

def audit_month(root,month):
    x=input_features(root,month); sig=make_signals(x)[RULE]; cf=context(x,sig)
    folds=FOLDS if month=='2026-11' else {'full_month':(month+'-01',(pd.Timestamp(month+'-01')+pd.offsets.MonthBegin(1)).strftime('%Y-%m-%d'))}
    gs={f:session_gate(x,candidate_plans(x,sig,cf,*bounds)[1]) for f,bounds in folds.items()}
    needed={k for gate in gs.values() for _,p,_,_ in gate if p for k in range(p[0],p[1]+1)}
    tape,meta=load_prices(root,x,needed)
    rows=[]
    for f,gate in gs.items():
        t,_=replay_partial(x,tape,gate);t['fold']=f;rows.append(t)
    t=pd.concat(rows,ignore_index=True)
    t=entry_context(x,cf,t);t['month']=month
    count,net=CONTROL[month]
    if len(t)!=count or abs(t.net.sum()-net)>.005:raise ValueError(f'control mismatch {month}: {len(t)} {t.net.sum()}')
    if not np.all(sig[t.entry_index.to_numpy()-1]==t.side):raise ValueError('signal mismatch')
    for col in ('anchor_breached_at_stop','recovery_tp1','recovery_entry'):
        t[col]=pd.Series(pd.NA,index=t.index,dtype='boolean')
    for col in ('stop_offset','stop_move','mfe','mae','horizon_mae'):
        t[col]=np.nan
    for ix,r in t[t.reason=='stop'].iterrows():
        e=int(r.entry_index);end=e+59
        arrays=[r.side*(tape[k]-r.entry) for k in range(e,end+1)]
        moves=np.concatenate(arrays);p=stopped_path(moves,-r.entry_distance)
        stop_minute=e+int(np.searchsorted(np.cumsum([len(a) for a in arrays]),p['stop_offset'],side='right'))
        if stop_minute!=r.exit_index or abs(p['stop_move']-r.gross)>1e-7:raise ValueError('first stop mismatch')
        for col,val in p.items():t.loc[ix,col]=val
    print(month,meta,len(t),round(t.net.sum(),3),flush=True)
    return t,meta

def stats(t):
    return dict(trades=len(t),stops=int((t.reason=='stop').sum()),losses=int((t.net<0).sum()),
        stop_pct=round(100*(t.reason=='stop').mean(),1) if len(t) else None,
        net=round(float(t.net.sum()),3),mean=round(float(t.net.mean()),3) if len(t) else None)

def masks(t):
    # Fixed interpretable boundaries; no search. Room <=0 means already broken.
    return {'M15 aligned':t.m15_bias>0,'M15 opposed':t.m15_bias<=0,
      'H1 aligned':t.hour_bias>0,'H1 opposed':t.hour_bias<=0,
      'Sweep age <=5':t.sweep_age<=5,'Sweep age >5':t.sweep_age>5,
      'Sweep depth >=1':t.sweep_depth>=1,'Sweep depth <1':t.sweep_depth<1,
      'Displacement >2 ATR':t.body_atr>2,'Displacement <=2 ATR':t.body_atr<=2,
      'Opposing level within 5':t.room60.gt(0)&t.room60.lt(5),'No nearby opposing level':t.room60.le(0)|t.room60.ge(5),
      'ATR >2.5':t.atr_prior>2.5,'ATR <=2.5':t.atr_prior<=2.5,
      'Directional taker ratio >58%':t.flow>.16,'Directional taker ratio <=58%':t.flow<=.16,
      'London':t.session=='london','Overlap':t.session=='overlap',
      'Long':t.side==1,'Short':t.side==-1}

def report(t):
    s=t[t.reason=='stop'];w=t[t.net>0];loss=t[t.net<0]
    medcols=['sweep_age','sweep_depth','entry_distance','body_atr','atr_prior','flow','room60','m15_bias','hour_bias']
    def med(z):return {k:round(float(z[k].median()),3) for k in medcols}
    def path(z):
        q=z[z.reason=='stop']
        return dict(stops=len(q),mfe_ge1=int((q.mfe>=1).sum()),mfe_ge2=int((q.mfe>=2).sum()),mfe_ge3=int((q.mfe>=3).sum()),mfe_ge4=int((q.mfe>=4).sum()),
          stop_within_5min=int((q.minutes<=5).sum()),anchor_breached_at_stop=int(q.anchor_breached_at_stop.eq(True).sum()),
          recovered_entry=int(q.recovery_entry.eq(True).sum()),recovered_tp1=int(q.recovery_tp1.eq(True).sum()),
          median_mfe=round(float(q.mfe.median()),3) if len(q) else None,
          median_horizon_mae=round(float(q.horizon_mae.median()),3) if len(q) else None)
    return dict(overall=stats(t),winners=len(w),stop_medians=med(s),winner_medians=med(w),
      exit_reasons={str(k):stats(g) for k,g in t.groupby('reason')},
      negative_timeouts=stats(loss[loss.reason=='timeout']),path=dict(all=path(t),**{m:path(t[t.month==m]) for m in MONTHS}),
      groups={k:dict(all=stats(t[v]),**{m:stats(t[v&(t.month==m)]) for m in MONTHS}) for k,v in masks(t).items()},
      limits=['All months already examined; retrospective, no selection or strategy promotion.',
       'Groups are observed trades, not a filtered schedule replay; skipping trades can change subsequent entries.',
       'Raw after-stop path to original 60-minute horizon, not achievable returns or justification to widen stops.',
       'Binance prints, Delta fee assumption 1.18 bps/side; execution, funding, spread and impact not modeled.'])

def main():
    p=argparse.ArgumentParser();p.add_argument('--data-root',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    frames=[];coverage={}
    for m in MONTHS:
        t,meta=audit_month(a.data_root/m,m);frames.append(t);coverage[m]=meta
    t=pd.concat(frames,ignore_index=True);t.to_csv(a.out/'trade_context.csv',index=False)
    summary=report(t);summary['coverage']=coverage
    (a.out/'summary.json').write_text(json.dumps(summary,indent=2,allow_nan=False))
    print(json.dumps(summary,indent=2),flush=True)
if __name__=='__main__':main()
