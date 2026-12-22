"""Descriptive forward paper results, grouped by UTC exit day."""
from datetime import datetime, timezone
import math

def summarize_paper(exits, objective=10):
    if not math.isfinite(objective) or objective<=0:
        raise ValueError("invalid objective")
    days={}
    seen=set()
    for p in exits:
        key=p["candidate_id"]
        if key in seen:
            raise ValueError("duplicate exit")
        seen.add(key)
        day=datetime.fromtimestamp(p["exit_ts"],timezone.utc).date().isoformat()
        points=float(p["net_points"])
        net=float(p["net"])
        if not all(math.isfinite(x) for x in (points,net)):
            raise ValueError("invalid outcome")
        d=days.setdefault(day,{"day":day,"trades":0,"net_points":0.0,"net":0.0,"targets":0,"stops":0,"timeouts":0})
        d["trades"]+=1
        d["net_points"]+=points
        d["net"]+=net
        if p["reason"] in ("target","stop","timeout"):
            d[p["reason"]+"s"]+=1
    rows=sorted(days.values(),key=lambda d:d["day"])
    for d in rows:
        d["objective_met"]=d["net_points"]>=objective
    n=len(rows)
    hits=sum(d["objective_met"] for d in rows)
    trades=sum(d["trades"] for d in rows)
    points=sum(d["net_points"] for d in rows)
    return {"mode":"paper","day_timezone":"UTC","objective_points":objective,
            "days_with_exits":n,"objective_days":hits,
            "objective_rate_active_exit_days":hits/n if n else None,
            "closed_trades":trades,"net_points":points,
            "mean_net_points_per_trade":points/trades if trades else None,
            "net_account_units":sum(d["net"] for d in rows),
            "days":rows,"live_probability":None}
