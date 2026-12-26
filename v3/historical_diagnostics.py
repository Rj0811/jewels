"""Descriptive diagnostics of already observed historical report trades."""
from collections import Counter,defaultdict
from statistics import median
import math
from historical_reporting import summarize

def risk_bucket(r,cost):
    if cost==0:return "zero_cost_assumption"
    x=r["risk_points"]/cost
    return "under_5x" if x<5 else "5_to_10x" if x<10 else "10_to_20x" if x<20 else "20x_or_more"

def entry_bucket(r):
    sign=1 if r["side"]=="BUY" else -1
    drift=sign*(r["entry"]-r["reference_close"])/r["risk_points"]
    return "favorable" if drift<0 else "0_to_0.25r" if drift<=.25 else "over_0.25r"

def excursion_bucket(r):
    x=r["mfe_points"]/r["risk_points"]
    return "under_0.5r" if x<.5 else "0.5_to_1r" if x<1 else "1_to_2r" if x<2 else "2r_or_more"

def grouped(trades,key):
    groups=defaultdict(list)
    for t in trades:groups[key(t)].append(t)
    return {k:summarize(v) for k,v in sorted(groups.items())}

def diagnose_policy(p,cost):
    complete=[r for r in p["trades"] if r["status"]=="complete"]
    losses=[r for r in complete if r["net_points"]<0]
    stopped=[r for r in complete if r["reason"]=="stop"]
    counter=[r.get("counterfactual_reference",{}) for r in p.get("overlap_examples",[])]
    eligible=[r for r in counter if r.get("status")=="complete"]
    counts=Counter((r["side"],r["zone"],(r.get("setup") or {}).get("formed_ts")) for r in complete if (r.get("setup") or {}).get("formed_ts") is not None)
    intervals=[b["entry_ts"]-a["entry_ts"] for a,b in zip(complete,complete[1:])]
    return dict(metrics=p["metrics"],skips=p["skips"],signals=p["signals"],
        median_initial_risk_points=median(r["risk_points"] for r in complete) if complete else None,
        median_minutes_between_completed_entries=median(intervals)/60 if intervals else None,
        gross_points_before_modeled_cost=math.fsum(r["net_points"]+cost for r in complete) if complete else None,
        total_modeled_cost_points=len(complete)*cost,
        risk_cost_buckets=grouped(complete,lambda r:risk_bucket(r,cost)),
        adverse_entry_buckets=grouped(complete,entry_bucket),
        fully_held_mfe_buckets=grouped(complete,excursion_bucket),
        losses_with_fully_held_mfe_at_least_1r=sum(r["mfe_points"]>=r["risk_points"] for r in losses),
        stop_exits_with_fully_held_mfe_at_least_1r=sum(r["mfe_points"]>=r["risk_points"] for r in stopped),
        repeated_setup_proxy_entries=sum(n-1 for n in counts.values() if n>1),
        same_setup_proxy_groups=sum(n>1 for n in counts.values()),
        overlap_sample=dict(examples=len(counter),completed=len(eligible),positive=sum(r["net_points"]>0 for r in eligible),
            net_points=math.fsum(r["net_points"] for r in eligible) if eligible else None,
            selection="first 100 reported examples; not representative or additive"),
        groups={k:p["groups"].get(k,{}) for k in ("model","zone","regime","volatility","session","month_utc")})

def diagnostics(dev,val):
    cost=dev["contract"]["settings"]["cost_points"]
    return dict(mode="historical_ohlcv_diagnostics_v1",execution_enabled=False,
        phases={r["phase"]:{k:diagnose_policy(p,cost) for k,p in r["policies"].items()} for r in (dev,val)},
        limitations=["Only recorded simulated entries; filtering can change subsequent eligibility and overlap.",
            "MFE/MAE omit terminal candles; excursion buckets do not prove a wider/tighter stop would improve outcomes.",
            "Repeated setup proxy uses side, zone and formation time; overlap sample is truncated.",
            "Volume definition unknown or declared; no order flow or actual fills."])
