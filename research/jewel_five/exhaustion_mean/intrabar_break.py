"""EMT with first raw-print crossing of the completed sweep candle."""
import argparse,json
from pathlib import Path
from collections import Counter
import numpy as np
import pandas as pd
from run import session,features,indicators,load_prices,metrics,FEE,HOLD,STOP,TP1,TP2
from download_inputs import MONTHS
NAMES=('intrabar_fixed_stop','intrabar_sweep_stop')

def candidates(x,z,start,end):
    start,end=pd.Timestamp(start,tz='UTC'),pd.Timestamp(end,tz='UTC')
    t=x.index;o,h,l,c,v=(x[k].to_numpy() for k in ('open','high','low','close','volume'))
    mean,sd,cvd,med=(z[k].to_numpy() for k in ('mean','sd','cvd','volume_median'))
    out=[]
    for i in range(60,len(x)-1):
        if t[i]<start or t[i]>=end or not session(t[i]) or t[i-60].date()!=t[i].date():continue
        if not np.isfinite(mean[i]+sd[i]) or sd[i]<=0 or not np.isfinite(med[i]) or med[i]<=0 or h[i]<=l[i]:continue
        for d,prev,ext in ((1,i-60+int(np.argmin(l[i-60:i])),l[i]),(-1,i-60+int(np.argmax(h[i-60:i])),h[i])):
            level=l[prev] if d==1 else h[prev]
            if d*(level-ext)<.1-1e-8 or d*(c[i]-level)<=0 or d*(mean[i]-ext)<1.5*sd[i]:continue
            wick=min(o[i],c[i])-l[i] if d==1 else h[i]-max(o[i],c[i])
            if d*(cvd[i]-cvd[prev])<=0 or v[i]<1.5*med[i] or wick/(h[i]-l[i])<.5:continue
            minutes=[]
            for j in range(i+1,min(i+4,len(x))):
                last=j+HOLD-1
                if last>=len(x) or t[last]>=end or not session(t[j]) or t[j].date()!=t[i].date() or t[last].weekday()>=5:break
                minutes.append(j)
            if minutes:out.append(dict(sweep=i,d=d,anchor=float(ext),break_level=float(h[i] if d==1 else l[i]),level=float(level),minutes=minutes))
    return out

def first_cross(p,tape,means):
    d,anchor,level=p['d'],p['anchor'],p['break_level']
    for j in p['minutes']:
        q=tape[j]
        # A breach of the original extreme cancels before the breakout.
        hit=np.flatnonzero((d*(q-anchor)<-1e-8)|(d*(q-level)>1e-8))
        if not len(hit):continue
        k=int(hit[0]);px=float(q[k])
        if d*(px-anchor)<-1e-8:return None,'anchor_breached'
        risk=d*(px-anchor)
        if not 0<risk<=STOP:return None,'anchor_distance'
        # Previous completed bar's cumulative mean is available at this minute.
        if not np.isfinite(means[j]) or d*(means[j]-px)<TP1:return None,'mean_too_close'
        return dict(sweep=p['sweep'],d=d,anchor=anchor,break_level=level,level=p['level'],e=j,offset=k,entry=px,last=j+HOLD-1,anchor_risk=risk),'eligible'
    return None,'no_cross'

def execute_intrabar(p,tape,mode):
    e,last,d,entry,offset=(p[k] for k in ('e','last','d','entry','offset'))
    risk=STOP if mode=='intrabar_fixed_stop' else p['anchor_risk']
    stop=-risk;ctc=d*(entry*(1+d*FEE/10000)/(1-d*FEE/10000)-entry)
    remain=1.;first=False;legs=[];peak=0.;trough=0.;exit_offset=offset
    for k in range(e,last+1):
        moves=d*(tape[k]-entry);cursor=offset+1 if k==e else 0
        while cursor<len(moves) and remain>1e-9:
            target=TP2 if first else TP1
            hit=np.flatnonzero((moves[cursor:]<=stop+1e-8)|(moves[cursor:]>=target-1e-8))
            upto=cursor+int(hit[0])+1 if len(hit) else len(moves)
            segment=moves[cursor:upto];peak=max(peak,float(segment.max()));trough=min(trough,float(segment.min()))
            if not len(hit):break
            ix=upto-1;move=float(moves[ix]);exit_offset=ix
            if move<=stop+1e-8:legs.append((remain,move,'ctc' if first else 'stop'));remain=0.;break
            if not first:first=True;legs.append((.7,TP1,'tp1'));remain=.3;stop=ctc
            else:legs.append((remain,TP2,'tp2'));remain=0.;break
            cursor=ix+1
        if remain<=1e-9:break
        if k==last:
            exit_offset=len(moves)-1;legs.append((remain,float(moves[-1]),'timeout'));remain=0.
    gross=sum(a*b for a,b,_ in legs);exit_price=entry+d*gross
    return dict(**p,risk=risk,exit_index=k,exit_offset=exit_offset,exit=exit_price,gross=gross,net=gross-FEE*(entry+exit_price)/10000,
                reason=legs[-1][-1],tp1=first,tp2=legs[-1][-1]=='tp2',mfe=peak,mae=-trough,legs=json.dumps(legs))

def replay(plans,tape,mode):
    busy=(-1,-1);rows=[]
    for p in sorted(plans,key=lambda p:(p['e'],p['offset'],p['sweep'],-p['d'])):
        if (p['e'],p['offset'])<=busy:continue
        r=execute_intrabar(p,tape,mode);rows.append(r)
        # Retain original research engine's no-reentry-in-exit-minute policy.
        busy=(r['exit_index'],float('inf'))
    return pd.DataFrame(rows)

def run(root,month,out):
    x=features(root,month);z=indicators(x)
    folds={'full':(month+'-01',(pd.Timestamp(month+'-01')+pd.offsets.MonthBegin(1)).strftime('%Y-%m-%d'))}
    if month=='2026-11':folds={'discovery':('2026-11-01','2026-11-15'),'validation':('2026-11-15','2026-11-22'),'holdout':('2026-11-22','2026-12-01')}
    built={f:candidates(x,z,*bounds) for f,bounds in folds.items()}
    needed={k for ps in built.values() for p in ps for k in range(p['minutes'][0],p['minutes'][-1]+HOLD)}
    tape,coverage=load_prices(root,x,needed);print(month,'coverage',coverage,flush=True)
    means=z['mean'].to_numpy();rows={n:[] for n in NAMES};summary={'month':month,'coverage':coverage,'folds':{},'full':{}};audit=[]
    for f,ps in built.items():
        plans=[];counts=Counter()
        for p in ps:
            q,reason=first_cross(p,tape,means);counts[reason]+=1
            a={k:v for k,v in p.items() if k!='minutes'};a.update(fold=f,reason=reason)
            if q:plans.append(q);a.update(entry_index=q['e'],entry_offset=q['offset'],entry=q['entry'])
            audit.append(a)
        summary['folds'][f]={'funnel':dict(counts),'variants':{}}
        for n in NAMES:
            t=replay(plans,tape,n);t['fold']=f
            if len(t):t['entry_minute']=x.index[t.e.to_numpy(dtype=int)];t['exit_minute']=x.index[t.exit_index.to_numpy(dtype=int)]
            rows[n].append(t);summary['folds'][f]['variants'][n]=dict(**metrics(t),eligible=len(plans),blocked=len(plans)-len(t))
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
    (out/'pooled_summary.json').write_text(json.dumps(s,indent=2,allow_nan=False));print(json.dumps(s,indent=2))
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--month',choices=MONTHS);p.add_argument('--data',type=Path);p.add_argument('--out',type=Path,required=True);p.add_argument('--aggregate',action='store_true');a=p.parse_args();a.out.mkdir(exist_ok=True,parents=True)
    if a.aggregate:aggregate(a.out)
    elif a.month and a.data:run(a.data,a.month,a.out)
    else:p.error('provide month/data or --aggregate')
