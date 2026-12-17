"""Research approximations, not proprietary course rules."""
import numpy as np
import pandas as pd

def features(f):
    o,h,l,c=[f[k] for k in ("open","high","low","close")]
    top=pd.concat([o,c],axis=1).max(axis=1)
    bot=pd.concat([o,c],axis=1).min(axis=1)
    a=(h-l).rolling(14).mean().shift()
    out=pd.DataFrame(index=f.index)
    for d,p in ((1,bot),(-1,top)):
        name="long" if d==1 else "short"
        pivot=(d*p.shift(2)<d*p.shift(4))&(d*p.shift(2)<d*p.shift(3))&(d*p.shift(2)<d*p.shift(1))&(d*p.shift(2)<d*p)
        anchors=[]; broken=False; line_prev=np.nan; touches=0
        trend=[]; retest=[]; qm=[]; double=[]
        opposite=h if d==1 else l
        local=opposite.shift(1).rolling(5).max() if d==1 else opposite.shift(1).rolling(5).min()
        major=opposite.shift(1).rolling(20).max() if d==1 else opposite.shift(1).rolling(20).min()
        for i in range(len(f)):
            if pivot.iloc[i]:
                anchors.append((i-2,float(p.iloc[i-2])))
                anchors=anchors[-3:]; broken=False; touches=0
            line=np.nan
            if len(anchors)>=2:
                j,x=anchors[-2]; k,y=anchors[-1]
                line=y+(y-x)/(k-j)*(i-k)
            tol=.25*a.iloc[i]
            near=np.isfinite(line) and abs(p.iloc[i]-line)<=tol
            valid=near and d*(c.iloc[i]-line)>=0
            if valid and i>anchors[-1][0]+2: touches+=1
            if np.isfinite(line) and d*(c.iloc[i]-line)<-tol: broken=True
            trend.append(bool(valid and touches>=1 and not broken))
            retest.append(bool(broken and near and d*(c.iloc[i]-line)>0))
            line_prev=line
            qm.append(bool(len(anchors)==3 and d*(anchors[-2][1]-anchors[-3][1])<0 and d*(anchors[-1][1]-anchors[-2][1])>0 and abs(anchors[-1][1]-anchors[-3][1])<=a.iloc[i]))
            double.append(bool(d*(c.iloc[i]-local.iloc[i])>0 and d*(c.iloc[i]-major.iloc[i])>0))
        out["trend_"+name]=trend; out["trend_retest_"+name]=retest
        out["qm_"+name]=qm; out["double_"+name]=double
        out["engulf_"+name]=(d*(c-o)>0)&(d*(c.shift()-o.shift())<0)&(top>=top.shift())&(bot<=bot.shift())
    return out

def storyline(raw):
    # Use completed daily/weekly bins only; last close versus prior close.
    result=pd.DataFrame(index=raw.index)
    for label,rule in (("daily","1D"),("weekly","W-MON")):
        closes=raw.close.resample(rule,closed="right",label="right").last().dropna()
        result[label]=np.sign(closes.diff()).reindex(raw.index,method="ffill").fillna(0)
    return result
