"""Independent quote replay and descriptive out-of-sample statistics."""
import math
from statistics import mean

def replay(candidate, quotes, horizon=3600, cost_points=0.0, max_gap=5):
    if horizon<=0 or max_gap<=0 or not math.isfinite(cost_points) or cost_points<0:
        raise ValueError("invalid replay settings")
    side=candidate["side"]
    if side not in ("BUY","SELL"):
        raise ValueError("invalid side")
    sign=1 if side=="BUY" else -1
    start=candidate["observed_ts"]
    target=sign*(candidate["target_reference"]-candidate["entry_reference"])
    stop=sign*(candidate["entry_reference"]-candidate["stop_reference"])
    if not all(math.isfinite(x) and x>0 for x in (target,stop,start)):
        raise ValueError("invalid candidate")
    entry=None
    last=start
    mfe=mae=0.0
    def result(status, ts=None, pnl=None):
        return {"status":status,"entry":entry,"exit_ts":ts,"gross_points":pnl,
                "net_points":None if pnl is None else pnl-cost_points,
                "mfe":mfe,"mae":mae,"model":candidate["model"]}
    for q in quotes:
        ts,bid,ask=q["ts"],q["bid"],q["ask"]
        if ts<=start and entry is None:
            continue
        if not all(math.isfinite(x) for x in (ts,bid,ask)) or not 0<bid<=ask or ts<=last or ts-last>max_gap:
            return result("censored")
        if entry is None:
            entry=ask if sign==1 else bid
            entered=ts
        last=ts
        pnl=sign*((bid if sign==1 else ask)-entry)
        mfe=max(mfe,pnl)
        mae=min(mae,pnl)
        if ts-entered>=horizon:
            return result("timeout",ts,pnl)
        if pnl>=target:
            return result("target",ts,pnl)
        if pnl<=-stop:
            return result("stop",ts,pnl)
    return result("censored")

def summarize(results, min_samples=100):
    if min_samples<1:
        raise ValueError("invalid sample minimum")
    rows=list(results)
    complete=[r for r in rows if r["status"] in ("target","stop","timeout")]
    n=len(complete)
    wins=sum(r["status"]=="target" for r in complete)
    p=wins/n if n else None
    interval=None
    if n:
        z=1.96
        center=(p+z*z/(2*n))/(1+z*z/n)
        half=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/(1+z*z/n)
        interval=[max(0,center-half),min(1,center+half)]
    return {"total":len(rows),"complete":n,"censored":len(rows)-n,
            "targets":wins,"stops":sum(r["status"]=="stop" for r in complete),
            "timeouts":sum(r["status"]=="timeout" for r in complete),
            "observed_target_rate":p,"wilson_interval_iid_only":interval,
            "mean_net_points":mean(r["net_points"] for r in complete) if n else None,
            "sample_minimum_met":n>=min_samples,
            "live_probability":None}
