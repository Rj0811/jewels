"""Causal 1H bias -> 5m raid -> displacement -> imbalance retest."""
import pandas as pd
import numpy as np

def generate(raw, htf, mode):
    if mode not in ("FVG","IFVG","BPR"):
        raise ValueError(mode)
    out=raw.copy()
    out["signal"]="HOLD"
    out["stop_loss"]=np.nan
    out["take_profit"]=np.nan
    # Completed hourly EMA slope and price alignment; no future pivots.
    ema=htf.close.ewm(span=20,adjust=False,min_periods=20).mean()
    bias=pd.Series(np.where((htf.close>ema)&(ema.diff()>0),1,np.where((htf.close<ema)&(ema.diff()<0),-1,0)),index=htf.index).reindex(raw.index,method="ffill").fillna(0)
    h,l,c,o=[raw[k].to_numpy() for k in ("high","low","close","open")]
    atr=pd.concat([raw.high-raw.low,(raw.high-raw.close.shift()).abs(),(raw.low-raw.close.shift()).abs()],axis=1).max(axis=1).rolling(14).mean().shift().to_numpy()
    highs=raw.high.rolling(12).max().shift().to_numpy()
    lows=raw.low.rolling(12).min().shift().to_numpy()
    gaps=[]
    setup=None
    zone=None
    for i in range(2,len(raw)):
        d=int(bias.iloc[i])
        if raw.index[i]-raw.index[i-1]>pd.Timedelta(minutes=5):
            setup=zone=None
            gaps=[]
        gaps=[g for g in gaps if i-g[0]<=24]
        if setup and (d!=setup[1] or i-setup[0]>18 or (d==1 and l[i]<setup[2]) or (d==-1 and h[i]>setup[2])):
            setup=zone=None
        if zone:
            j,a,b=zone
            if (d==1 and c[i]<a) or (d==-1 and c[i]>b):
                setup=zone=None
            elif i>j and l[i]<=b and h[i]>=a and ((d==1 and c[i]>b) or (d==-1 and c[i]<a)):
                sl=setup[2]-d*.1*atr[i]
                if np.isfinite(sl) and d*(c[i]-sl)>0:
                    out.iat[i,out.columns.get_loc("signal")]="BUY" if d==1 else "SELL"
                    out.iat[i,out.columns.get_loc("stop_loss")]=sl
                    out.iat[i,out.columns.get_loc("take_profit")]=c[i]+2*(c[i]-sl)
                setup=zone=None
        if not setup and ((d==1 and l[i]<lows[i] and c[i]>lows[i]) or (d==-1 and h[i]>highs[i] and c[i]<highs[i])):
            setup=[i,d,l[i] if d==1 else h[i],None]
        if setup and i>setup[0] and d*(c[i]-o[i])>=1.2*atr[i] and ((d==1 and c[i]>h[i-1]) or (d==-1 and c[i]<l[i-1])):
            setup[3]=i
        fresh=None
        if raw.index[i]-raw.index[i-2]==pd.Timedelta(minutes=10):
            if l[i]>h[i-2]: fresh=(i,1,h[i-2],l[i])
            elif h[i]<l[i-2]: fresh=(i,-1,h[i],l[i-2])
        if setup and setup[3] is not None and zone is None:
            if mode=="FVG" and fresh and fresh[1]==d and i-1>=setup[3]:
                zone=(i,fresh[2],fresh[3])
            elif mode=="IFVG":
                for j,s,a,b in reversed(gaps):
                    if s==-d and j< i and ((d==1 and c[i]>b and c[i-1]<=b) or (d==-1 and c[i]<a and c[i-1]>=a)):
                        zone=(i,a,b)
                        break
            elif mode=="BPR" and fresh and fresh[1]==d and i-1>=setup[3]:
                for j,s,a,b in reversed(gaps):
                    lo,hi=max(a,fresh[2]),min(b,fresh[3])
                    if s==-d and lo<hi:
                        zone=(i,lo,hi)
                        break
        if fresh: gaps.append(fresh)
    return out
