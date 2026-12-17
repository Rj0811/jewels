"""Experimental JULS: completed-bar SNR + raid + displacement + unified retest."""
import numpy as np
import pandas as pd
from collections import Counter

def frames(raw, n):
    r=raw.resample(f"{n}min",label="right",closed="right")
    return r.agg(dict(open="first",high="max",low="min",close="last")).loc[r.close.count().eq(n//5)].dropna()

def atr(f):
    return pd.concat([f.high-f.low,(f.high-f.close.shift()).abs(),(f.low-f.close.shift()).abs()],axis=1).max(axis=1).rolling(14).mean()

def generate(raw):
    out=raw.copy()
    out["signal"]="HOLD"
    for k in ["stop_loss","take_profit","trail_long","trail_short","score"]: out[k]=np.nan
    out["entry_model"]=""
    counts=Counter()
    hourly=frames(raw,60)
    ema=hourly.close.ewm(span=20,min_periods=20,adjust=False).mean()
    bias=pd.Series(np.where((hourly.close>ema)&(ema.diff()>0),1,np.where((hourly.close<ema)&(ema.diff()<0),-1,0)),index=hourly.index).reindex(raw.index,method="ffill").fillna(0).to_numpy()
    events={}
    for n in (60,240):
        f=frames(raw,n); a=atr(f)
        for i in range(2,len(f)):
            p,q=f.iloc[i-1],f.iloc[i]
            if f.index[i]-f.index[i-1]!=pd.Timedelta(minutes=n): continue
            d=1 if p.close<p.open and q.close>q.open else -1 if p.close>p.open and q.close<q.open else 0
            if not d or not np.isfinite(a.iloc[i]): continue
            line=(p.close+q.open)/2
            wick=min(p.low,q.low) if d==1 else max(p.high,q.high)
            if d*(q.close-line)<.8*a.iloc[i]: continue
            events.setdefault(f.index[i],[]).append([d,min(line,wick),max(line,wick),i,n])
    h,l,c,o=[raw[k].to_numpy() for k in ("high","low","close","open")]
    a=atr(raw).shift().to_numpy()
    fifteen=frames(raw,15)
    hi=fifteen.high.rolling(4).max().shift(); lo=fifteen.low.rolling(4).min().shift()
    # Prior completed 15m range, excluding the current 15m candle.
    hi=fifteen.high.rolling(4).max().reindex(raw.index,method="ffill").shift(3).to_numpy()
    lo=fifteen.low.rolling(4).min().reindex(raw.index,method="ffill").shift(3).to_numpy()
    levels=[]; gaps=[]; setup=None; zone=None; sh=sl=np.nan
    cols={k:out.columns.get_loc(k) for k in out.columns}
    for i,t in enumerate(raw.index):
        if i and t-raw.index[i-1]!=pd.Timedelta(minutes=5):
            setup=zone=None; gaps=[]; sh=sl=np.nan
        if i>=4 and t-raw.index[i-4]==pd.Timedelta(minutes=20):
            if h[i-2]>max(h[i-4],h[i-3],h[i-1],h[i]): sh=h[i-2]
            if l[i-2]<min(l[i-4],l[i-3],l[i-1],l[i]): sl=l[i-2]
        if np.isfinite(a[i]):
            out.iat[i,cols["trail_long"]]=sl-.1*a[i]
            out.iat[i,cols["trail_short"]]=sh+.1*a[i]
        d=int(bias[i]); touched=[]; remaining=[]
        for z in levels:
            s,x,y,created=z
            if i-created>576: continue
            if l[i]<=y and h[i]>=x:
                if (s==1 and c[i]>=x) or (s==-1 and c[i]<=y): touched.append(z)
                # First touch consumes freshness; strong close through flips role.
                if s*(c[i]-(x if s==1 else y))<0 and np.isfinite(a[i]) and abs(c[i]-o[i])>=1.2*a[i]:
                    remaining.append([-s,x,y,i])
            else: remaining.append(z)
        levels=remaining
        if setup and (d!=setup[1] or i-setup[0]>18 or d*( (l[i] if d==1 else h[i])-setup[2])<0):
            setup=zone=None
        if zone:
            j,x,y,model=zone
            if d*(c[i]-(x if d==1 else y))<0: setup=zone=None
            elif i>j and l[i]<=y and h[i]>=x and d*(c[i]-(y if d==1 else x))>0:
                stop=setup[2]-d*.1*a[i]
                risk=d*(c[i]-stop)
                road=[d*((z[1] if d==1 else z[2])-c[i]) for z in levels if z[0]==-d]
                if np.isfinite(risk) and risk>0 and not any(0<v<2*risk for v in road):
                    for k,v in dict(signal="BUY" if d==1 else "SELL",stop_loss=stop,take_profit=c[i]+d*2*risk,score=85,entry_model=model).items(): out.iat[i,cols[k]]=v
                    counts[model]+=1
                else: counts["risk_or_roadblock"]+=1
                setup=zone=None
        if not setup and d and np.isfinite(a[i]) and any(z[0]==d for z in touched):
            if (d==1 and l[i]<lo[i]<c[i]) or (d==-1 and h[i]>hi[i]>c[i]):
                setup=[i,d,l[i] if d==1 else h[i],None]; counts["sweep"]+=1
        if setup and i>setup[0] and setup[3] is None and d*(c[i]-o[i])>=1.2*a[i]:
            pivot=sh if d==1 else sl
            if np.isfinite(pivot) and d*(c[i]-pivot)>0 and d*(c[i-1]-pivot)<=0:
                setup[3]=i; counts["displacement"]+=1
        gaps=[g for g in gaps if i-g[0]<=24]
        fresh=None
        if i>=2 and t-raw.index[i-2]==pd.Timedelta(minutes=10):
            if l[i]>h[i-2]: fresh=(i,1,h[i-2],l[i])
            elif h[i]<l[i-2]: fresh=(i,-1,h[i],l[i-2])
        if setup and setup[3] is not None and zone is None:
            if fresh and fresh[1]==d and i-1>=setup[3]:
                zone=(i,fresh[2],fresh[3],"FVG")
                for j,s,x,y in reversed(gaps):
                    low,high=max(x,fresh[2]),min(y,fresh[3])
                    if s==-d and low<high: zone=(i,low,high,"BPR"); break
            else:
                for j,s,x,y in reversed(gaps):
                    if s==-d and d*(c[i]-(y if d==1 else x))>0 and d*(c[i-1]-(y if d==1 else x))<=0:
                        zone=(i,x,y,"IFVG"); break
        if fresh: gaps.append(fresh)
        for s,x,y,_,_ in events.get(t,[]): levels.append([s,x,y,i])
    return out,dict(counts)
