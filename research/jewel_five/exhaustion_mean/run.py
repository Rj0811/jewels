"""Independent, frozen exhaustion-mean reversion experiment. Research only."""
import argparse,calendar,json
from pathlib import Path
from collections import Counter
import numpy as np
import pandas as pd
from download_inputs import MONTHS
FEE=1.18;STOP=5.;TP1=5.;TP2=10.;HOLD=60
NAMES=('sweep_mean','cvd','absorption','full_exhaustion')
PRIMARY='full_exhaustion'

def session(t):
    m=t.hour*60+t.minute
    return t.weekday()<5 and (420<=m<630 or 780<=m<1020)

def features(root,month):
    paths=list((root/'klines').glob('*.zip'))
    if len(paths)!=1:raise ValueError('expected one kline archive')
    x=pd.read_csv(paths[0]).sort_values('open_time')
    x.index=pd.to_datetime(x.open_time,unit='ms',utc=True)
    y,m=map(int,month.split('-'));expected=pd.date_range(month+'-01',periods=calendar.monthrange(y,m)[1]*1440,freq='min',tz='UTC')
    if not x.index.equals(expected):raise ValueError('incomplete or duplicate monthly candles')
    return x

def indicators(x):
    day=x.index.normalize();p=(x.high+x.low+x.close)/3;v=x.volume
    w=v.groupby(day).cumsum();mean=(p*v).groupby(day).cumsum()/w.replace(0,np.nan)
    var=(p*p*v).groupby(day).cumsum()/w.replace(0,np.nan)-mean*mean
    # VWAP proxy uses typical-price weighted bars, not exact tick-level VWAP.
    # Only earlier completed candles enter the sweep's mean and deviation.
    return pd.DataFrame({'mean':mean.groupby(day).shift(),'sd':np.sqrt(var.clip(lower=0)).groupby(day).shift(),
      'cvd':(2*x.taker_buy_volume-v).groupby(day).cumsum(),
      'volume_median':v.shift().rolling(60).median()},index=x.index)

def confirm(x,z,i,d,anchor,start,end):
    """First qualifying closed reversal bar within 3 minutes; next open only."""
    o,h,l,c=(x[k].to_numpy() for k in ('open','high','low','close'));t=x.index
    midpoint=(h[i]+l[i])/2
    for j in range(i+1,min(i+4,len(x)-1)):
        if not session(t[j]) or t[j].date()!=t[i].date() or t[j]>=end:return None,'boundary'
        adverse=l[j] if d==1 else h[j]
        if d*(adverse-anchor)<0:return None,'anchor_breached'
        if d*(c[j]-midpoint)<=0 or d*(c[j]-o[j])<=0:continue
        e=j+1;last=e+HOLD-1
        if last>=len(x) or t[last]>=end or t[e]<start or not session(t[e]) or t[last].weekday()>=5:return None,'boundary'
        entry=float(o[e]);mean=float(z['mean'].iloc[j])
        # Mean available before confirmation bar; ensure room for TP1.
        if not 0<d*(entry-anchor)<=5:return None,'anchor_distance'
        if not np.isfinite(mean) or d*(mean-entry)<5:return None,'mean_too_close'
        return dict(e=e,last=last,d=d,entry=entry,sweep=i,signal=j,anchor=float(anchor),mean=mean,midpoint=float(midpoint)), 'confirmed'
    return None,'no_confirmation'

def setups(x,z,start,end):
    start,end=pd.Timestamp(start,tz='UTC'),pd.Timestamp(end,tz='UTC')
    t=x.index;h,l,c,v=(x[k].to_numpy() for k in ('high','low','close','volume'))
    mean,sd,cvd,med=(z[k].to_numpy() for k in ('mean','sd','cvd','volume_median'))
    plans=[];counts=Counter();audit=[]
    for i in range(60,len(x)-1):
        if t[i]<start or t[i]>=end or not session(t[i]) or t[i-60].date()!=t[i].date():continue
        if not np.isfinite(mean[i]+sd[i]) or sd[i]<=0:continue
        for d,prev,ext in ((1,i-60+int(np.argmin(l[i-60:i])),l[i]),(-1,i-60+int(np.argmax(h[i-60:i])),h[i])):
            level=l[prev] if d==1 else h[prev]
            if d*(level-ext)<.1-1e-8 or d*(c[i]-level)<=0:continue
            if d*(mean[i]-ext)<1.5*sd[i]:continue
            counts['extended_sweep']+=1
            divergence=bool(d*(cvd[i]-cvd[prev])>0)
            wick=(min(x.open.iloc[i],c[i])-l[i]) if d==1 else (h[i]-max(x.open.iloc[i],c[i]))
            absorption=bool(np.isfinite(med[i]) and med[i]>0 and v[i]>=1.5*med[i] and h[i]>l[i] and wick/(h[i]-l[i])>=.5)
            p,reason=confirm(x,z,i,d,ext,start,end);counts[reason]+=1
            a=dict(sweep_index=i,side=d,level=float(level),anchor=float(ext),prior_vwap=float(mean[i]),prior_sd=float(sd[i]),divergence=divergence,absorption=absorption,reason=reason)
            if p:
                p.update(divergence=divergence,absorption=absorption,level=float(level));plans.append(p);a['entry_index']=p['e']
            audit.append(a)
    return plans,dict(counts),audit

def allowed(p,name):
    return name=='sweep_mean' or (name=='cvd' and p['divergence']) or (name=='absorption' and p['absorption']) or (name=='full_exhaustion' and p['divergence'] and p['absorption'])

def load_prices(root,x,needed):
    paths=list((root/'trades').glob('*.zip'))
    if len(paths)!=1:raise ValueError('expected one raw trade archive')
    wanted=np.zeros(len(x),bool);wanted[list(needed)]=True
    base=int(x.index[0].timestamp())//60;parts={};n=0;last_id=-1;processed=0
    for chunk in pd.read_csv(paths[0],usecols=['id','price','time'],chunksize=750000):
        ids=chunk.id.to_numpy()
        if ids[0]<=last_id or np.any(np.diff(ids)<=0):raise ValueError('trade IDs not strictly increasing')
        last_id=ids[-1];processed+=len(ids)
        idx=chunk.time.to_numpy()//60000-base;valid=(idx>=0)&(idx<len(x));mask=valid.copy();mask[valid]=wanted[idx[valid]]
        if not mask.any():continue
        a=idx[mask];prices=chunk.price.to_numpy()[mask];n+=len(prices)
        cuts=np.r_[0,np.flatnonzero(np.diff(a))+1,len(a)]
        for i,j in zip(cuts[:-1],cuts[1:]):parts.setdefault(int(a[i]),[]).append(prices[i:j].copy())
    tape={k:np.concatenate(v) if len(v)>1 else v[0] for k,v in parts.items()}
    if needed-set(tape):raise ValueError('missing raw candidate minutes')
    verify_ohlc(x,tape)
    return tape,dict(archive_trade_rows=processed,raw_prints_in_windows=n,required_minutes=len(needed),covered_minutes=len(tape),verified_ohlc_minutes=len(tape))

def verify_ohlc(x,tape):
    cols=x[['open','high','low','close']].to_numpy()
    bad=[]
    for k,q in tape.items():
        observed=(q[0],q.max(),q.min(),q[-1])
        if not np.allclose(observed,cols[k],rtol=0,atol=1e-7):
            bad.append((str(x.index[k]),observed,cols[k].tolist()))
    if bad:raise ValueError(f'raw OHLC mismatch in {len(bad)}/{len(tape)} minutes; examples {bad[:3]}')

def execute(p,tape):
    e,last,d,entry=(p[k] for k in ('e','last','d','entry'))
    if abs(tape[e][0]-entry)>1e-7:raise ValueError('raw opening price discrepancy')
    ctc=d*(entry*(1+d*FEE/10000)/(1-d*FEE/10000)-entry)
    stop=-STOP;remain=1.;first=False;legs=[];peak=0.;trough=0.
    for k in range(e,last+1):
        moves=d*(tape[k]-entry);cursor=0
        while cursor<len(moves) and remain>1e-9:
            target=TP2 if first else TP1
            hit=np.flatnonzero((moves[cursor:]<=stop+1e-8)|(moves[cursor:]>=target-1e-8))
            upto=cursor+int(hit[0])+1 if len(hit) else len(moves)
            segment=moves[cursor:upto];peak=max(peak,float(segment.max()));trough=min(trough,float(segment.min()))
            if not len(hit):break
            ix=upto-1;move=float(moves[ix])
            if move<=stop+1e-8:legs.append((remain,move,'ctc' if first else 'stop'));remain=0.;break
            if not first:first=True;legs.append((.7,TP1,'tp1'));remain=.3;stop=ctc
            else:legs.append((remain,TP2,'tp2'));remain=0.;break
            cursor=ix+1
        if remain<=1e-9:break
        if k==last:legs.append((remain,float(moves[-1]),'timeout'));remain=0.
    gross=sum(a*b for a,b,_ in legs);exit_price=entry+d*gross
    return dict(**p,exit_index=k,exit=exit_price,gross=gross,net=gross-FEE*(entry+exit_price)/10000,
                reason=legs[-1][-1],tp1=first,tp2=legs[-1][-1]=='tp2',mfe=peak,mae=-trough,legs=json.dumps(legs))

def replay(plans,tape,name):
    busy=-1;rows=[];counts=Counter()
    for p in sorted((p for p in plans if allowed(p,name)),key=lambda p:(p['e'],p['sweep'],-p['d'])):
        if p['e']<=busy:counts['blocked']+=1;continue
        r=execute(p,tape);rows.append(r);busy=r['exit_index'];counts['taken']+=1
    return pd.DataFrame(rows),dict(counts)

def metrics(t,bps=FEE):
    if t.empty:return dict(trades=0,net=0.,gross=0.,win_rate=0.,tp1=0,tp2=0,stops=0,drawdown=0.,pf=None)
    net=t.gross-bps*(t.entry+t.exit)/10000;eq=np.r_[0,net.cumsum().to_numpy()];loss=-net[net<0].sum()
    return dict(trades=len(t),net=round(float(net.sum()),3),gross=round(float(t.gross.sum()),3),win_rate=round(float((net>0).mean()*100),2),
      tp1=int(t.tp1.sum()),tp2=int(t.tp2.sum()),stops=int((t.reason=='stop').sum()),drawdown=round(float((np.maximum.accumulate(eq)-eq).max()),3),pf=round(float(net[net>0].sum()/loss),3) if loss else None)

def audit(root,month,out):
    x=features(root,month);z=indicators(x)
    folds={'full':(month+'-01',(pd.Timestamp(month+'-01')+pd.offsets.MonthBegin(1)).strftime('%Y-%m-%d'))}
    if month=='2026-11':folds={'discovery':('2026-11-01','2026-11-15'),'validation':('2026-11-15','2026-11-22'),'holdout':('2026-11-22','2026-12-01')}
    built={f:setups(x,z,*bounds) for f,bounds in folds.items()}
    needed={k for ps,_,_ in built.values() for p in ps for k in range(p['e'],p['last']+1)}
    tape,coverage=load_prices(root,x,needed);print(month,'coverage',coverage,flush=True)
    results={};allrows={n:[] for n in NAMES};diagnostic=[]
    for f,(ps,counts,audit_rows) in built.items():
        results[f]={'funnel':counts,'variants':{}}
        for a in audit_rows:a['fold']=f;diagnostic.append(a)
        for n in NAMES:
            t,c=replay(ps,tape,n);t['fold']=f
            if len(t):t['entry_time']=x.index[t.e.to_numpy(dtype=int)];t['exit_time']=x.index[t.exit_index.to_numpy(dtype=int)]
            allrows[n].append(t);results[f]['variants'][n]=dict(**metrics(t),schedule=c)
    pd.DataFrame(diagnostic).to_csv(out/f'{month}_setup_audit.csv',index=False)
    full={}
    for n,rows in allrows.items():
        t=pd.concat(rows,ignore_index=True);t.to_csv(out/f'{month}_{n}.csv',index=False)
        full[n]={'costs':{str(b):metrics(t,b) for b in (0,FEE,1.5,2.)}}
        print(month,n,full[n]['costs'][str(FEE)],flush=True)
    summary=dict(month=month,role='untouched_earlier_transfer' if month=='2026-05' else 'previously_inspected',primary=PRIMARY,
        coverage=coverage,folds=results,full=full,promotion_allowed=False)
    (out/f'{month}_summary.json').write_text(json.dumps(summary,indent=2,allow_nan=False))

def aggregate(out):
    summary={}
    for name in NAMES:
        frames=[pd.read_csv(out/f'{m}_{name}.csv') for m in MONTHS]
        t=pd.concat(frames,ignore_index=True)
        summary[name]={'costs':{str(b):metrics(t,b) for b in (0,FEE,1.5,2.)},'months':{m:metrics(t0) for m,t0 in zip(MONTHS,frames)}}
    (out/'pooled_summary.json').write_text(json.dumps(summary,indent=2,allow_nan=False))
    print(json.dumps(summary,indent=2),flush=True)
def main():
    p=argparse.ArgumentParser();p.add_argument('--data',type=Path);p.add_argument('--month',choices=MONTHS);p.add_argument('--out',type=Path,required=True);p.add_argument('--aggregate',action='store_true');a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    if a.aggregate:aggregate(a.out)
    elif a.data and a.month:audit(a.data,a.month,a.out)
    else:p.error('provide month and data or --aggregate')
if __name__=='__main__':main()
