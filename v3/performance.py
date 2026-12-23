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


def closed_metrics(exits):
    """Closed simulated positions only; undefined ratios remain null."""
    rows=list(exits)
    ids=set()
    points=[]
    units=[]
    targets=0
    last=-math.inf
    for p in rows:
        key=p["candidate_id"]
        t=p["exit_ts"]
        pt=p["net_points"]
        net=p["net"]
        if (key in ids or p["reason"] not in ("target","stop","timeout")
                or not all(isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v)
                           for v in (t,pt,net)) or t<last):
            raise ValueError("invalid closed-position sequence")
        ids.add(key)
        last=t
        points.append(pt)
        units.append(net)
        targets+=p["reason"]=="target"
    def factor(values):
        loss=sum(-v for v in values if v<0)
        return sum(v for v in values if v>0)/loss if loss else None
    cumulative=peak=drawdown=0.0
    for v in units:
        cumulative+=v
        peak=max(peak,cumulative)
        drawdown=max(drawdown,peak-cumulative)
    n=len(rows)
    return dict(closed_trades=n,targets=targets,target_rate=targets/n if n else None,
                mean_net_points=sum(points)/n if n else None,
                mean_net_account_units=sum(units)/n if n else None,
                profit_factor_points=factor(points),profit_factor_account_units=factor(units),
                closed_equity_drawdown_account_units=drawdown if n else None,
                net_points=sum(points) if n else None,net_account_units=sum(units) if n else None)


def observed_day_metrics(days,objective):
    """Count zero-exit observed-book days; never invent unobserved days."""
    observed=[d for d in days if d["book_observations"]>0]
    n=len(observed)
    pts=[d["net_points"] for d in observed]
    return dict(observed_book_days=n,positive_day_fraction=sum(p>0 for p in pts)/n if n else None,
                objective_day_fraction=sum(p>=objective for p in pts)/n if n else None,
                observed_days_without_exits=sum(d["closed_trades"]==0 for d in observed),
                exits_on_unobserved_days=sum(d["closed_trades"] for d in days if d["book_observations"]==0))
