"""November-only V2 experiment. No live execution. V1 holdout was previously examined."""
import argparse
import json
import sys
from pathlib import Path
import numpy as np
import pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from discover import features, simulate, stats, tick_audit, FOLDS, COST

def recent(s, n):
    return s.astype(int).rolling(n, min_periods=1).max().astype(bool)

def market_structure(x):
    """Pivot at i-2 can be confirmed only after completed bar i."""
    h,l,c=x.high.to_numpy(),x.low.to_numpy(),x.close.to_numpy()
    n=len(x)
    hi=np.full(n,np.nan); lo=hi.copy()
    rh=hi.copy(); rl=hi.copy()
    hp=[]; lp=[]
    for i in range(n):
        if i>=4:
            p=i-2
            if h[p]>max(h[p-2],h[p-1],h[p+1],h[p+2]):
                hp=(hp+[(p,h[p])])[-2:]
            if l[p]<min(l[p-2],l[p-1],l[p+1],l[p+2]):
                lp=(lp+[(p,l[p])])[-2:]
        for pivots,level,line in [(hp,hi,rh),(lp,lo,rl)]:
            if pivots:
                level[i]=pivots[-1][1]
            if len(pivots)==2 and i-pivots[-1][0]<=60:
                (a,y),(b,z)=pivots
                line[i]=z+(z-y)/(b-a)*(i-b)
    return pd.DataFrame({"pivot_hi":hi,"pivot_lo":lo,"resistance_line":rh,"support_line":rl},index=x.index)

def gaps(x):
    """Track latest bullish/bearish FVG and inverted/balanced intervals.
    A gap requires the three-bar formation to have closed. Retests begin
    on the next bar. Zones expire at 30 bars or after close invalidation."""
    h,l,c,o=(x[k].to_numpy() for k in ["high","low","close","open"])
    atr=x.atr.shift().to_numpy()
    out={name:np.zeros(len(x),bool) for name in ["fvg_l","fvg_s","ifvg_l","ifvg_s","bpr_l","bpr_s"]}
    active={1:None,-1:None}; inverse={1:None,-1:None}; balanced=None
    for i in range(2,len(x)):
        for d in (1,-1):
            for zones,prefix in ((active,"fvg"),(inverse,"ifvg")):
                z=zones[d]
                if z is None: continue
                a,b,birth=z
                invalid=c[i]<a if d==1 else c[i]>b
                if i-birth>30 or invalid:
                    if invalid and i-birth<=30 and zones is active:
                        inverse[-d]=(a,b,i)
                    zones[d]=None
                    continue
                if i>birth:
                    hit=(l[i]<=b and c[i]>b and c[i]>o[i]) if d==1 else (h[i]>=a and c[i]<a and c[i]<o[i])
                    if hit:
                        out[prefix+("_l" if d==1 else "_s")][i]=True
                        zones[d]=None
        if balanced is not None:
            a,b,birth=balanced
            if i-birth>30:
                balanced=None
            elif i>birth:
                if l[i]<=b and c[i]>b and c[i]>o[i]:
                    out["bpr_l"][i]=True; balanced=None
                elif h[i]>=a and c[i]<a and c[i]<o[i]:
                    out["bpr_s"][i]=True; balanced=None
        # Use actual gap of at least 0.1 prior ATR; remember the opposite
        # gap from before close invalidation so overlapping ranges are possible.
        if np.isfinite(atr[i]) and atr[i]>0:
            for d,a,b in ((1,h[i-2],l[i]),(-1,h[i],l[i-2])):
                if b-a < .1*atr[i]: continue
                opposite=active[-d] or inverse[d]
                if opposite is not None and i-opposite[2]<=30:
                    low=max(a,opposite[0]); high=min(b,opposite[1])
                    if high>low: balanced=(low,high,i)
                active[d]=(a,b,i)
    return pd.DataFrame(out,index=x.index)

def make_signals(x):
    s=market_structure(x); g=gaps(x)
    c,o,h,l=(x[k] for k in ["close","open","high","low"])
    # Completed hourly candles only; align on candle close timestamp.
    hourly=c.resample("1h",label="right",closed="left").last()
    ema=hourly.ewm(span=8,adjust=False,min_periods=8).mean()
    bias=(hourly-ema).reindex(x.index+pd.Timedelta(minutes=1),method="ffill").set_axis(x.index)
    # prior pivot/line avoids counting the new pivot confirmation as a breakout
    ms_l=c>s.pivot_hi.shift(); ms_s=c<s.pivot_lo.shift()
    tl_l=(c>s.resistance_line.shift())&(c.shift()<=s.resistance_line.shift(2))
    tl_s=(c<s.support_line.shift())&(c.shift()>=s.support_line.shift(2))
    sweep_l=(l<x.lo60)&(c>x.lo60)
    sweep_s=(h>x.hi60)&(c<x.hi60)
    near_l,near_s=recent(sweep_l,15),recent(sweep_s,15)
    dis_l=(c-o>.8*x.atr.shift())&(c>h.shift().rolling(5).max())
    dis_s=(o-c>.8*x.atr.shift())&(c<l.shift().rolling(5).min())
    seq_l,seq_s=recent(near_l&dis_l,15),recent(near_s&dis_s,15)
    zone_l=g.fvg_l|g.ifvg_l|g.bpr_l
    zone_s=g.fvg_s|g.ifvg_s|g.bpr_s
    flow_l,flow_s=x.flow>.12,x.flow<-.12
    book_l,book_s=x.depth>0,x.depth<0
    trend_l,trend_s=bias>0,bias<0
    liquid=(x.atr>=.7)&(x.volume_ratio>=.8)
    pairs={
        "sweep_displacement": (near_l&dis_l,near_s&dis_s),
        "sweep_displacement_flow": (near_l&dis_l&flow_l,near_s&dis_s&flow_s),
        "sweep_displacement_bias": (near_l&dis_l&trend_l,near_s&dis_s&trend_s),
        "sweep_displacement_bias_flow": (near_l&dis_l&trend_l&flow_l,near_s&dis_s&trend_s&flow_s),
        "sweep_displacement_structure": (near_l&dis_l&ms_l,near_s&dis_s&ms_s),
        "sweep_trendline_break": (near_l&tl_l&flow_l,near_s&tl_s&flow_s),
        "sweep_zone_retest": (seq_l&zone_l,seq_s&zone_s),
        "sweep_zone_retest_flow": (seq_l&zone_l&flow_l,seq_s&zone_s&flow_s),
        "sweep_zone_retest_bias": (seq_l&zone_l&trend_l,seq_s&zone_s&trend_s),
        "full_zone_confluence": (seq_l&zone_l&trend_l&flow_l&book_l,seq_s&zone_s&trend_s&flow_s&book_s),
        "fvg_ifvg_bpr_trend": (zone_l&trend_l&flow_l,zone_s&trend_s&flow_s),
        "sweep_displacement_regime": (near_l&dis_l&liquid&flow_l,near_s&dis_s&liquid&flow_s),
        "structure_break_flow": (ms_l&~ms_l.shift(fill_value=False)&flow_l&trend_l,ms_s&~ms_s.shift(fill_value=False)&flow_s&trend_s),
        "trendline_zone_flow": (recent(tl_l,10)&zone_l&flow_l,recent(tl_s,10)&zone_s&flow_s),
    }
    print("concept events",g.sum().to_dict(),flush=True)
    return {name:np.where(a&~b,1,np.where(b&~a,-1,0)) for name,(a,b) in pairs.items()}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--data",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--tick-audit",action="store_true")
    a=p.parse_args(); a.out.mkdir(parents=True,exist_ok=True)
    x=features(a.data)
    if len(x)!=43200 or str(x.index[0].date())!="2026-11-01" or str(x.index[-1].date())!="2026-11-30":
        raise ValueError("V2 November 2026 experiment requires complete November data only")
    sig=make_signals(x)
    candidates=[]
    for name,signal in sig.items():
        for horizon in (30,60):
            d=stats(simulate(x,signal,"discovery",horizon))
            v=stats(simulate(x,signal,"validation",horizon))
            candidates.append(dict(rule=name,horizon=horizon,discovery=d,validation=v))
    eligible=[r for r in candidates if all(r[k]["trades"]>=20 and r[k]["mean_net"]>0 for k in ("discovery","validation"))]
    pool=eligible or [r for r in candidates if min(r[k]["trades"] for k in ("discovery","validation"))>=20]
    if not pool: raise RuntimeError("insufficient development trades")
    winner=max(pool,key=lambda r:min(r[k]["mean_net"] for k in ("discovery","validation")))
    print("locked",winner,"eligible",len(eligible),flush=True)
    (a.out/"development_candidates.json").write_text(json.dumps(candidates,indent=2))
    name,horizon=winner["rule"],winner["horizon"]
    results={}; audit={}
    for fold in FOLDS:
        t=simulate(x,sig[name],fold,horizon)
        t.to_csv(a.out/f"{fold}_trades.csv",index=False)
        results[fold]={str(b):stats(t,b) for b in [0,1,2,4]}
        if a.tick_audit and fold=="holdout":
            print("raw tick audit",len(t),flush=True)
            q,meta=tick_audit(a.data,t); q.to_csv(a.out/"holdout_tick_trades.csv",index=False)
            audit=dict(checks=meta,cost_sensitivity={str(b):stats(q,b) for b in [0,1,2,4]})
    summary=dict(version="V2",candidates=len(candidates),eligible_count=len(eligible),selection=winner,
                 results=results,tick_audit=audit,folds=FOLDS,promotion_allowed=False,
                 note="November-only retrospective comparison; previously examined V1 holdout, not independent. Fixed 5-point target and stop; same costs as V1.")
    (a.out/"summary.json").write_text(json.dumps(summary,indent=2))
    print(json.dumps(summary,indent=2),flush=True)
if __name__=="__main__": main()
