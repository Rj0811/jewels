"""Standalone M1 liquidity sweep / sweep-candle breakout experiment."""
import argparse,json
from collections import Counter
from pathlib import Path
import numpy as np
import pandas as pd
from run import session,features,indicators,load_prices,execute,metrics,FEE,HOLD
from download_inputs import MONTHS

NAMES=('sweep_midpoint','sweep_break','sweep_break_hold','exhaustion_break','exhaustion_break_hold')
def confirmation(o,h,l,c,i,d,kind):
    """Evaluate closed candles only. Return confirmation and breakout indices."""
    anchor=l[i] if d==1 else h[i]
    level=(h[i]+l[i])/2 if kind=='midpoint' else (h[i] if d==1 else l[i])
    for j in range(i+1,min(i+4,len(c)-1)):
        adverse=l[j] if d==1 else h[j]
        if d*(adverse-anchor)<0:return None
        if d*(c[j]-level)<=0 or d*(c[j]-o[j])<=0:continue
        if kind!='hold':return j,j
        k=j+1
        if k>=len(c)-1:return None
        if d*((l[k] if d==1 else h[k])-anchor)<0:return None
        if d*(c[k]-level)<=0:return None
        return k,j
    return None

def build(x,z,start,end):
    start,end=pd.Timestamp(start,tz='UTC'),pd.Timestamp(end,tz='UTC')
    t=x.index;o,h,l,c,v=(x[k].to_numpy() for k in ('open','high','low','close','volume'))
    mean,sd,cvd,med=(z[k].to_numpy() for k in ('mean','sd','cvd','volume_median'))
    plans={n:[] for n in NAMES};counts=Counter();audit=[]
    for i in range(60,len(x)-1):
        if t[i]<start or t[i]>=end or not session(t[i]) or t[i-60].date()!=t[i].date():continue
        for d,prev,ext in ((1,i-60+int(np.argmin(l[i-60:i])),l[i]),(-1,i-60+int(np.argmax(h[i-60:i])),h[i])):
            level=l[prev] if d==1 else h[prev]
            if d*(level-ext)<.1-1e-8 or d*(c[i]-level)<=0:continue
            counts['sweep']+=1
            wick=(min(o[i],c[i])-l[i]) if d==1 else h[i]-max(o[i],c[i])
            full=bool(np.isfinite(mean[i]+sd[i]) and sd[i]>0 and d*(mean[i]-ext)>=1.5*sd[i] and d*(cvd[i]-cvd[prev])>0 and np.isfinite(med[i]) and med[i]>0 and v[i]>=1.5*med[i] and h[i]>l[i] and wick/(h[i]-l[i])>=.5)
            for kind in ('midpoint','break','hold'):
                names={'midpoint':['sweep_midpoint'],'break':['sweep_break','exhaustion_break'],'hold':['sweep_break_hold','exhaustion_break_hold']}[kind]
                q=confirmation(o,h,l,c,i,d,kind)
                for n in names:
                    if n.startswith('exhaustion') and not full:continue
                    a=dict(variant=n,sweep=i,side=d,anchor=float(ext),level=float(level),break_level=float(h[i] if d==1 else l[i]))
                    reason='no_confirmation'
                    if q:
                        j,b=q;e=j+1;last=e+HOLD-1
                        if last>=len(x) or t[last]>=end or not all(session(t[k]) and t[k].date()==t[i].date() for k in range(i+1,e+1)) or t[last].weekday()>=5:reason='boundary'
                        elif not 0<d*(o[e]-ext)<=5:reason='anchor_distance'
                        elif n.startswith('exhaustion') and (not np.isfinite(mean[j]) or d*(mean[j]-o[e])<5):reason='mean_too_close'
                        else:
                            reason='eligible'
                            p=dict(e=e,last=last,d=d,entry=float(o[e]),sweep=i,signal=j,breakout=b,anchor=float(ext),level=float(level),break_level=a['break_level'])
                            plans[n].append(p);a['entry_index']=e
                    a['reason']=reason;counts[n+':'+reason]+=1;audit.append(a)
    return plans,dict(counts),audit

def replay(plans,tape):
    busy=-1;rows=[]
    for p in sorted(plans,key=lambda p:(p['e'],p['sweep'],-p['d'])):
        if p['e']<=busy:continue
        r=execute(p,tape);rows.append(r);busy=r['exit_index']
    return pd.DataFrame(rows)

def run(root,month,out):
    x=features(root,month);z=indicators(x)
    folds={'full':(month+'-01',(pd.Timestamp(month+'-01')+pd.offsets.MonthBegin(1)).strftime('%Y-%m-%d'))}
    if month=='2026-11':folds={'discovery':('2026-11-01','2026-11-15'),'validation':('2026-11-15','2026-11-22'),'holdout':('2026-11-22','2026-12-01')}
    built={f:build(x,z,*bounds) for f,bounds in folds.items()}
    needed={k for ps,_,_ in built.values() for pp in ps.values() for p in pp for k in range(p['e'],p['last']+1)}
    tape,coverage=load_prices(root,x,needed);print(month,'coverage',coverage,flush=True)
    rows={n:[] for n in NAMES};summary={'month':month,'coverage':coverage,'folds':{},'full':{}};audit=[]
    for f,(ps,counts,aa) in built.items():
        summary['folds'][f]={'funnel':counts,'variants':{}}
        for a in aa:a['fold']=f;audit.append(a)
        for n in NAMES:
            t=replay(ps[n],tape);t['fold']=f
            if len(t):t['entry_time']=x.index[t.e.to_numpy(dtype=int)];t['exit_time']=x.index[t.exit_index.to_numpy(dtype=int)]
            rows[n].append(t);summary['folds'][f]['variants'][n]=dict(**metrics(t),eligible=len(ps[n]),blocked=len(ps[n])-len(t))
    pd.DataFrame(audit).to_csv(out/f'{month}_setup_audit.csv',index=False)
    for n,rr in rows.items():
        t=pd.concat(rr,ignore_index=True);t.to_csv(out/f'{month}_{n}.csv',index=False)
        summary['full'][n]={str(b):metrics(t,b) for b in (0,FEE,1.5,2.)}
        print(month,n,summary['full'][n][str(FEE)],flush=True)
    (out/f'{month}_summary.json').write_text(json.dumps(summary,indent=2,allow_nan=False))

def aggregate(out):
    s={}
    for n in NAMES:
        frames=[pd.read_csv(out/f'{m}_{n}.csv') for m in MONTHS];t=pd.concat(frames,ignore_index=True)
        s[n]={'costs':{str(b):metrics(t,b) for b in (0,FEE,1.5,2.)},'months':{m:metrics(t0) for m,t0 in zip(MONTHS,frames)}}
    (out/'pooled_summary.json').write_text(json.dumps(s,indent=2,allow_nan=False))
    print(json.dumps(s,indent=2))
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--month',choices=MONTHS);p.add_argument('--data',type=Path);p.add_argument('--out',type=Path,required=True);p.add_argument('--aggregate',action='store_true');a=p.parse_args();a.out.mkdir(exist_ok=True,parents=True)
    if a.aggregate:aggregate(a.out)
    elif a.month and a.data:run(a.data,a.month,a.out)
    else:p.error('provide month/data or --aggregate')
