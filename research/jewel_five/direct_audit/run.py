"""Locked five-point direct gate, full raw print audit; no selection or live orders."""
import argparse,calendar,json,sys
from pathlib import Path
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from discover import candles,FOLDS
from v2.run import make_signals
from v3.run import metrics,RULE
from v2_loss_review.run import Config as ExitConfig,execute,context
from retest_entry.run import Config,find_plan,run_schedule
from exit_analysis.run import load_prices
from delta_cost.reprice import FEE_BPS

LOCKED=Config(5.,0,'fixed5',True)
HORIZON=60

def input_features(root,month):
    x=candles(root,'klines')
    y,m=map(int,month.split('-'))
    expected=pd.date_range(f'{month}-01',periods=calendar.monthrange(y,m)[1]*1440,freq='min',tz='UTC')
    if not x.index.equals(expected):raise ValueError('missing, duplicate or wrong-month candles')
    c,o,h,l=(x[k] for k in ('close','open','high','low'))
    x['atr']=pd.concat([h-l,(h-c.shift()).abs(),(l-c.shift()).abs()],axis=1).max(axis=1).rolling(20).mean()
    x['hi60']=h.shift().rolling(60).max()
    x['lo60']=l.shift().rolling(60).min()
    x['flow']=2*x.taker_buy_volume.rolling(5).sum()/x.volume.rolling(5).sum()-1
    x['volume_ratio']=x.volume/x.volume.rolling(60).median().shift()
    # These inputs are accessed by OTHER candidate signals/context columns
    # but neither the locked V2 rule nor its anchor uses them.
    x['depth']=np.nan;x['oi_change']=np.nan
    return x

def candidate_plans(x,sig,cf,start,end):
    start,end=(pd.Timestamp(v,tz='UTC') for v in (start,end))
    base=[];gate=[]
    t=x.index
    for i in np.flatnonzero(sig):
        i=int(i);e=i+1;last=e+HORIZON-1
        if last>=len(t) or t[i]<start or t[last]>=end or any(t[j].weekday()>=5 for j in (i,e,last)):continue
        d=int(sig[i]);entry=float(x.open.iloc[e])
        base.append((e,last,d,entry,entry-d*5))
        p,reason,resolve=find_plan(x,i,d,float(cf.anchor.iloc[i]),LOCKED,end)
        gate.append((i,p,reason,resolve))
    return base,gate

def baseline(x,ps,tape):
    rows=[];next_entry=0
    for p in ps:
        if p[0]<next_entry:continue
        q=execute(x,p,ExitConfig('fixed_target'),tape)
        rows.append(q);next_entry=q['exit_index']+1
    return pd.DataFrame(rows)

def stats(t):
    costs={str(b):metrics(t,b) for b in (0,FEE_BPS,1.5,2.,4.)}
    be=None if t.empty else round(float(10000*(t.side*(t.exit-t.entry)).sum()/(t.entry+t.exit).sum()),4)
    return dict(costs=costs,break_even_bps_per_side=be)

def audit(root,month,out):
    x=input_features(root,month);sig=make_signals(x)[RULE];cf=context(x,sig)
    folds=FOLDS if month=='2026-11' else {'independent_month':('2026-10-01','2026-11-01')}
    planned={f:candidate_plans(x,sig,cf,*bounds) for f,bounds in folds.items()}
    needed={k for ps,_ in planned.values() for e,last,*_ in ps for k in range(e,last+1)}
    tape,meta=load_prices(root,x,needed);print(month,'raw coverage',meta,flush=True)
    allrows={'baseline':[],'direct_gate':[]};results={}
    for f,(ps,gs) in planned.items():
        b=baseline(x,ps,tape);g,counts=run_schedule(x,gs,cf,tape)
        for n,z in [('baseline',b),('direct_gate',g)]:
            allrows[n].append(z);z.to_csv(out/f'{month}_{f}_{n}.csv',index=False)
        results[f]={'baseline':stats(b),'direct_gate':stats(g),'dispositions':counts}
    full={n:stats(pd.concat(z,ignore_index=True)) for n,z in allrows.items()}
    if month=='2026-11':
        # Reproduce previously published raw final-period control and gate.
        for n,tr,net in [('baseline',101,-74.919),('direct_gate',27,-13.296)]:
            m=results['holdout'][n]['costs']['2.0']
            if m['trades']!=tr or abs(m['net_points']-net)>.005:raise ValueError(f'November regression mismatch {n}: {m}')
    result=dict(month=month,raw_coverage=meta,folds=results,full=full,
        fee_bps=FEE_BPS,locked_config=dict(max_distance=5,wait_bars=0,stop=5,target=5,horizon=60),
        limitations=['Raw price print replay, next observed open entry if within zone, no queue/spread/latency/funding/impact.',
          'UTC weekdays, no overlapping, full horizon must fit partition, November uses prior fold boundaries; October one full month.',
          'October not previously reviewed in this research history; no retuning after October. Binance not Delta execution.'],
        promotion_allowed=False)
    (out/f'{month}_summary.json').write_text(json.dumps(result,indent=2))
    print(month,'result',json.dumps(full),flush=True)
    return result

def main():
    p=argparse.ArgumentParser();p.add_argument('--month',choices=['2026-10','2026-11'],required=True);p.add_argument('--data',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True);audit(a.data,a.month,a.out)
if __name__=='__main__':main()
