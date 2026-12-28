"""Causal XAUUSDT five-point hypothesis research; no broker or live execution."""
import argparse
import json
from pathlib import Path
import numpy as np
import pandas as pd

FOLDS = {"discovery": ("2026-11-01", "2026-11-15"),
         "validation": ("2026-11-15", "2026-11-22"),
         "holdout": ("2026-11-22", "2026-12-01")}
TARGET = STOP = 5.0
COST = 2.0  # assumed all-in bps per side, not a verified account fee

def archives(root, category):
    paths = sorted((root / category).glob("*.zip"))
    if not paths:
        raise FileNotFoundError(category)
    return pd.concat([pd.read_csv(p) for p in paths], ignore_index=True)

def candles(root, category):
    x = archives(root, category).sort_values("open_time")
    x.index = pd.to_datetime(x.open_time, unit="ms", utc=True)
    if x.index.has_duplicates:
        raise ValueError(f"duplicate bars: {category}")
    return x

def known_asof(series, index, lag, tolerance):
    # index is bar OPEN, which is earlier than the signal decision at bar CLOSE.
    # Explicit availability lags leave an additional safety margin.
    series = series.sort_index()
    series = series[~series.index.duplicated(keep="last")]
    return series.reindex(index - pd.Timedelta(lag), method="ffill",
                          tolerance=pd.Timedelta(tolerance)).set_axis(index)

def features(root):
    x = candles(root, "klines")
    if not (x.index.to_series().diff().dropna() == pd.Timedelta("1min")).all():
        raise ValueError("missing bars")
    c, o, h, l = (x[k] for k in ["close", "open", "high", "low"])
    x["atr"] = pd.concat([h-l, (h-c.shift()).abs(), (l-c.shift()).abs()],axis=1).max(axis=1).rolling(20).mean()
    x["ema20"] = c.ewm(span=20, adjust=False).mean()
    x["ema60"] = c.ewm(span=60, adjust=False).mean()
    x["flow"] = 2*x.taker_buy_volume.rolling(5).sum()/x.volume.rolling(5).sum()-1
    x["volume_ratio"] = x.volume/x.volume.rolling(60).median().shift()
    x["ret5"] = c-c.shift(5)
    for n in [15, 60]:
        x[f"hi{n}"] = h.shift().rolling(n).max()
        x[f"lo{n}"] = l.shift().rolling(n).min()
    d = archives(root, "bookDepth")
    d = d[d.percentage.isin([-1,1])].copy()
    d.index = pd.to_datetime(d.timestamp, utc=True)
    d = d.pivot_table(index=d.index, columns="percentage", values="notional", aggfunc="last")
    imbalance = (d[-1]-d[1])/(d[-1]+d[1])
    x["depth"] = known_asof(imbalance, x.index, "1min", "5min")
    m = archives(root, "metrics")
    m.index = pd.to_datetime(m.create_time, utc=True)
    oi = known_asof(m.sum_open_interest, x.index, "5min", "15min")
    x["oi_change"] = oi.pct_change(15, fill_method=None)
    x["basis"] = candles(root,"markPriceKlines").close-candles(root,"indexPriceKlines").close
    x["premium"] = candles(root,"premiumIndexKlines").close
    f = archives(root,"fundingRate")
    f.index = pd.to_datetime(f.calc_time,unit="ms",utc=True)
    x["funding"] = known_asof(f.last_funding_rate,x.index,"1min","12h")
    return x

def signals(x):
    c,o,h,l = (x[k] for k in ["close","open","high","low"])
    up = x.ema20 > x.ema60
    dn = x.ema20 < x.ema60
    flow_l,flow_s = x.flow>.12,x.flow<-.12
    depth_l,depth_s = x.depth>.05,x.depth<-.05
    active = x.volume_ratio>1.15
    breakout = (c>x.hi15,c<x.lo15)
    sweep = ((l<x.lo15)&(c>x.lo15)&(c>o),(h>x.hi15)&(c<x.hi15)&(c<o))
    sweep60 = ((l<x.lo60)&(c>x.lo60)&(c>o),(h>x.hi60)&(c<x.hi60)&(c<o))
    pullback = (up&(l<=x.ema20)&(c>x.ema20)&(c>o),dn&(h>=x.ema20)&(c<x.ema20)&(c<o))
    impulse = (x.ret5>x.atr*1.5,x.ret5 < -x.atr*1.5)
    def with_filter(pair, a,b): return pair[0]&a,pair[1]&b
    pairs = {"breakout15":breakout,"breakout15_flow":with_filter(breakout,flow_l,flow_s),
             "breakout15_active_flow":with_filter(breakout,flow_l&active,flow_s&active),
             "sweep15":sweep,"sweep15_flow":with_filter(sweep,flow_l,flow_s),
             "sweep60":sweep60,"sweep60_flow":with_filter(sweep60,flow_l,flow_s),
             "pullback":pullback,"pullback_flow":with_filter(pullback,flow_l,flow_s),
             "pullback_flow_depth":with_filter(pullback,flow_l&depth_l,flow_s&depth_s),
             "impulse":impulse,"impulse_flow":with_filter(impulse,flow_l,flow_s),
             "flow_depth":(flow_l&depth_l&up,flow_s&depth_s&dn),
             "breakout_oi":with_filter(breakout,flow_l&(x.oi_change>0),flow_s&(x.oi_change>0)),
             "sweep_basis":with_filter(sweep,x.basis<0,x.basis>0),
             "sweep_premium":with_filter(sweep,x.premium<0,x.premium>0)}
    def encode(pair):
        a,b=pair
        return np.where(a&~b,1,np.where(b&~a,-1,0))
    return {k:encode(v) for k,v in pairs.items()}

def simulate(x, signal, fold, horizon):
    signal = np.asarray(signal)
    start,end=map(lambda t:pd.Timestamp(t,tz="UTC"),FOLDS[fold])
    o,h,l,c=(x[k].to_numpy() for k in ["open","high","low","close"])
    t=x.index
    trades=[]
    next_allowed=1
    # Signal on completed bar i, entry on next minute i+1. Exit before
    # partition boundary and UTC weekend; no overlapping positions.
    for i in np.flatnonzero(signal):
        e=i+1
        if e<next_allowed or e>=len(t) or t[i]<start or t[e]>=end or t[e].weekday()>=5:
            continue
        if t[i].weekday()>=5:
            continue
        last=e+horizon-1
        if last>=len(t) or t[last]>=end or t[last].weekday()>=5:
            continue
        side=int(signal[i]); entry=float(o[e])
        tp=entry+side*TARGET; sl=entry-side*STOP
        exit_price=float(c[last]); reason="timeout"; j=last; ambiguous=False
        for k in range(e,last+1):
            stop= l[k]<=sl if side==1 else h[k]>=sl
            target=h[k]>=tp if side==1 else l[k]<=tp
            if stop or target:
                j=k; ambiguous=bool(stop and target)
                if stop:
                    exit_price=float(min(o[k],sl) if side==1 else max(o[k],sl))
                    reason="stop"
                else:
                    exit_price=tp; reason="target"
                break
        trades.append(dict(entry_time=t[e].isoformat(),exit_minute=t[j].isoformat(),side=side,
                           entry=entry,exit=exit_price,target=tp,stop=sl,reason=reason,ambiguous=ambiguous))
        next_allowed=j+1
    return pd.DataFrame(trades)

def stats(trades, bps=COST):
    if trades.empty:
        return dict(trades=0,net_points=0,mean_net=0,profit_factor=None,win_rate=0,targets=0,drawdown=0)
    net=trades.side*(trades.exit-trades.entry)-bps*(trades.entry+trades.exit)/10000
    cum=net.cumsum().to_numpy(); equity=np.r_[0,cum]
    loss=-net[net<0].sum()
    return dict(trades=len(net),net_points=round(float(net.sum()),3),mean_net=round(float(net.mean()),4),
                profit_factor=round(float(net[net>0].sum()/loss),3) if loss>0 else None,
                win_rate=round(float((net>0).mean()*100),2),targets=int((trades.reason=="target").sum()),
                drawdown=round(float((np.maximum.accumulate(equity)-equity).max()),3),
                ambiguous=int(trades.ambiguous.sum()))

def tick_audit(root, trades):
    """Raw price tape verifies first crossing and actual stop fill in exit minutes.
    Target fill assumed at limit, not guaranteed by displayed trade."""
    if trades.empty:
        return trades, {}
    result=trades.copy()
    entries=pd.to_datetime(result.entry_time,utc=True).astype("int64").to_numpy()//60_000_000_000
    exits=pd.to_datetime(result.exit_minute,utc=True).astype("int64").to_numpy()//60_000_000_000
    needed=np.unique(np.r_[entries,exits])
    tape={}
    for p in sorted((root/"trades").glob("*.zip")):
        for chunk in pd.read_csv(p,usecols=["id","time","price"],chunksize=750000):
            minutes=chunk.time.to_numpy()//60000
            selected=chunk[np.isin(minutes,needed)].assign(minute=minutes[np.isin(minutes,needed)])
            for minute,g in selected.groupby("minute",sort=False):
                tape.setdefault(int(minute),[]).append(g[["id","price"]].to_numpy())
    prices={k:np.concatenate(v)[np.argsort(np.concatenate(v)[:,0],kind="stable"),1] for k,v in tape.items()}
    missing=0; entry_mismatch=0; changed=0; unmatched=0
    for i,trade in result.iterrows():
        a,b=prices.get(int(entries[i])),prices.get(int(exits[i]))
        if a is None or b is None:
            missing+=1; continue
        if not np.isclose(a[0],trade.entry,atol=.00001,rtol=0):
            entry_mismatch+=1
        move=trade.side*(b-trade.entry)
        hit=np.flatnonzero((move>=TARGET-1e-8)|(move<=-STOP+1e-8))
        if len(hit):
            k=hit[0]
            price=trade.target if move[k]>0 else b[k]
            reason="target" if move[k]>0 else "stop"
        elif trade.reason=="timeout":
            price=b[-1]; reason="timeout"
        else:
            unmatched+=1; continue
        if reason!=trade.reason or abs(price-trade.exit)>1e-8:
            changed+=1
        result.loc[i,["exit","reason"]]=[price,reason]
    return result,dict(minutes=len(needed),missing_trades=missing,entry_mismatches=entry_mismatch,
                       changed_exits=changed,unmatched_exits=unmatched)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--data",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--tick-audit",action="store_true")
    a=p.parse_args(); a.out.mkdir(parents=True,exist_ok=True)
    x=features(a.data); sig=signals(x)
    print("bars",len(x),"feature coverage",x[["depth","oi_change","funding","basis","premium"]].notna().mean().to_dict(),flush=True)
    candidates=[]
    for name,s in sig.items():
        for horizon in [30,60]:
            d=stats(simulate(x,s,"discovery",horizon)); v=stats(simulate(x,s,"validation",horizon))
            candidates.append(dict(rule=name,horizon=horizon,discovery=d,validation=v))
    # Eligibility based solely on development folds; if no candidate passes,
    # choose a failed hypothesis for diagnostic holdout, not a promotion.
    eligible=[r for r in candidates if all(r[k]["trades"]>=20 and r[k]["mean_net"]>0 for k in ["discovery","validation"])]
    pool=eligible or [r for r in candidates if r["discovery"]["trades"]>=20 and r["validation"]["trades"]>=20]
    if not pool: raise RuntimeError("insufficient sample")
    winner=max(pool,key=lambda r:min(r["discovery"]["mean_net"],r["validation"]["mean_net"]))
    name,horizon=winner["rule"],winner["horizon"]
    print("locked winner",winner,"eligible",len(eligible),flush=True)
    results={}; audited={}
    for fold in FOLDS:
        t=simulate(x,sig[name],fold,horizon)
        t.to_csv(a.out/f"{fold}_trades.csv",index=False)
        results[fold]={str(b):stats(t,b) for b in [0,1,2,4]}
        if a.tick_audit and fold=="holdout":
            print("auditing tick exits",len(t),flush=True)
            q,meta=tick_audit(a.data,t)
            q.to_csv(a.out/"holdout_tick_trades.csv",index=False)
            audited={"checks":meta,"cost_sensitivity":{str(b):stats(q,b) for b in [0,1,2,4]}}
    baselines={}
    for label,s in {"always_long":np.ones(len(x)),"always_short":-np.ones(len(x)),
                    "momentum5":np.sign(x.ret5.fillna(0))}.items():
        baselines[label]=stats(simulate(x,s,"holdout",horizon))
    summary=dict(folds=FOLDS,selection=winner,eligible_count=len(eligible),candidates=len(candidates),
                 target=TARGET,stop=STOP,cost_bps_per_side=COST,results=results,holdout_baselines=baselines,
                 tick_audit=audited,promotion_allowed=False,
                 note="Research only; one month and no independent second-month replication.")
    (a.out/"summary.json").write_text(json.dumps(summary,indent=2))
    (a.out/"development_candidates.json").write_text(json.dumps(candidates,indent=2))
    print(json.dumps(summary,indent=2),flush=True)

if __name__=="__main__": main()
