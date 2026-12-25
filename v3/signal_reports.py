"""Immutable daily IST signal reports and bounded multi-day descriptive summaries."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import hashlib
import math
import os
from pathlib import Path
import sqlite3
import time

from journal import writer_lease
from production_status import finite, count, read_object, flag_contract
from research_runner import write_json
from signal_analytics import analyze, IST, HORIZON, MAX_GAP, MAX_CANDIDATES

DAYS = 14
LAG = HORIZON + 2*MAX_GAP
MODE = "recorded_signal_daily"
COUNTS = ("total", "buys", "sells", "complete", "targets", "stops", "timeouts",
          "censored", "pending", "invalid")
MEANS = ("mean_net_points", "mean_gross_points", "mean_mfe", "mean_mae", "mean_realized_r")


def source_id(path):
    # Stable origin label without publishing a VM filesystem path.
    return hashlib.sha256(os.path.normcase(str(Path(path).resolve())).encode()).hexdigest()


def days_before(now):
    today = datetime.fromtimestamp(now, IST).date()
    return [today-timedelta(days=i) for i in range(DAYS,0,-1)]


def eligible_at(day):
    return datetime.combine(day+timedelta(days=1), datetime.min.time(), IST).timestamp()+LAG


def _summary(s):
    if any(not count(s[k]) or s[k]>MAX_CANDIDATES for k in COUNTS):
        raise ValueError("invalid outcome counts")
    n=s["complete"]
    if (s["total"]!=n+s["censored"]+s["pending"]+s["invalid"] or
        n!=s["targets"]+s["stops"]+s["timeouts"] or
        s["buys"]+s["sells"]>s["total"] or s["pending"]):
        raise ValueError("inconsistent or unfinished outcomes")
    if any((not finite(s[k]) if n else s[k] is not None) for k in MEANS):
        raise ValueError("invalid completed-outcome mean")
    rate=s["targets"]/n if n else None
    if s["observed_target_rate"]!=rate:
        raise ValueError("inconsistent target rate")
    return {k:s[k] for k in COUNTS+MEANS+("observed_target_rate",)}


def _counts(d):
    if not isinstance(d,dict) or any(not isinstance(k,str) or not count(v) for k,v in d.items()):
        raise ValueError("invalid decision counts")
    return dict(d)


def _groups(d, overall):
    if not isinstance(d,dict):
        raise ValueError("invalid groups")
    groups={k:_summary(v) for k,v in d.items()}
    if any(sum(v[k] for v in groups.values())!=overall[k] for k in COUNTS):
        raise ValueError("group counts do not reconcile")
    return groups


def project(r, symbol, day, now, origin, cost):
    flag_contract(r,MODE,symbol)
    if (r["date"]!=day.isoformat() or r["timezone"]!="IST" or r["source_id"]!=origin or
        r["completeness_verified"] is not False or r["independent_overlapping_observations"] is not True or
        not finite(r["as_of"]) or not eligible_at(day)<=r["as_of"]<=now or
        r["horizon_seconds"]!=HORIZON or r["max_gap_seconds"]!=MAX_GAP or
        not finite(r["cost_points"]) or r["cost_points"]<0):
        raise ValueError("incompatible daily report")
    if r["cost_points"]!=cost:
        return dict(day=day.isoformat(),status="cost_mismatch",cost_points=r["cost_points"])
    s=_summary(r["summary"])
    models=_groups(r["models"],s)
    regimes=_groups(r["regimes"],s)
    stats={k:r[k] for k in ("snapshots","candidate_snapshots","rejected_snapshots","duplicate_records")}
    if any(not count(v) for v in stats.values()) or stats["candidate_snapshots"]+stats["rejected_snapshots"]!=stats["snapshots"]:
        raise ValueError("invalid snapshot reconciliation")
    reasons=_counts(r["rejection_reasons"])
    if any(n>stats["rejected_snapshots"] for n in reasons.values()):
        raise ValueError("invalid rejection counts")
    ready={}
    for k,v in r["readiness"].items():
        if not count(v["checked"]) or not count(v["failed"]) or not 0<=v["failed"]<=v["checked"]<=stats["snapshots"]:
            raise ValueError("invalid readiness")
        ready[k]={"checked":v["checked"],"failed":v["failed"]}
    return dict(day=day.isoformat(),status="loaded" if stats["snapshots"] or s["total"] else "no_decision_evidence",
                checked_at=r["as_of"],cost_points=cost,summary=s,models=models,regimes=regimes,
                rejection_reasons=reasons,readiness=ready,**stats)


def _report_root(work_dir):
    root=Path(work_dir)
    folder=root/"signal-daily"
    if root.is_symlink() or folder.is_symlink():
        raise ValueError("symlink report directory")
    return folder


def generate(c, now=None):
    """Fill only missing reports in the last 14 completed IST days, after outcome lag."""
    now=time.time() if now is None else now
    path=c["recording"]["db"]
    if not Path(path).is_file():
        raise ValueError("recording journal unavailable")
    cost=c["recording"]["cost_points"]
    folder=_report_root(c["work_dir"])
    folder.mkdir(parents=True,exist_ok=True)
    origin=source_id(path)
    written, skipped, failed, awaiting=[],[],[],[]
    # Cooperating manual and scheduled writers cannot overwrite each other.
    with writer_lease(folder/"reports"):
        for day in days_before(now):
            name=day.isoformat()
            if now<eligible_at(day):
                awaiting.append(name)
                continue
            out=folder/(name+".json")
            if out.exists() or out.is_symlink():
                skipped.append(name)
                continue
            try:
                data=analyze(path,c["symbol"],name,cost_points=cost,now=now)
                # Details are still available via the direct per-day journal view.
                data.pop("signals")
                data.update(schema_version=1,mode=MODE,source_id=origin)
                project(data,c["symbol"],day,now,origin,cost)
                write_json(out,data)
                written.append(name)
            except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error, ArithmeticError):
                failed.append(name)
    return dict(status="partial_error" if failed else "written" if written else "already_exists",
                written=written,skipped=skipped,failed=failed,awaiting_horizon=awaiting,execution_enabled=False)


def merge(rows):
    out={k:sum(r[k] for r in rows) for k in COUNTS}
    n=out["complete"]
    # Candidate-weighted, not unweighted daily averages. No inferred P&L curve.
    out["observed_target_rate"]=out["targets"]/n if n else None
    for k in MEANS:
        out[k]=math.fsum(r[k]*(r["complete"]/n) for r in rows if r["complete"]) if n else None
    return out


def _merge_groups(days,key):
    groups=defaultdict(list)
    for day in days:
        for name,s in day[key].items():
            groups[name].append(s)
    return {k:merge(v) for k,v in sorted(groups.items())}


def read_trends(work_dir, path, symbol, cost, *, days=DAYS, now=None):
    now=time.time() if now is None else now
    if type(days)!=int or not 1<=days<=DAYS or not finite(cost) or cost<0:
        raise ValueError("invalid trend settings")
    out=dict(schema_version=1,mode="recorded_signal_trends",symbol=symbol,timezone="IST",
             checked_at=now,cost_points=cost,requested_days=days,status="not_configured",days=[],
             summary=None,models={},regimes={},rejection_reasons={},readiness={},
             execution_enabled=False,live_probability=None,completeness_verified=False,
             independent_overlapping_observations=True)
    if work_dir is None:
        return out
    try:
        folder=_report_root(work_dir)
    except ValueError:
        return dict(out,status="unavailable")
    origin=source_id(path)
    for day in days_before(now)[-days:]:
        item=dict(day=day.isoformat(),status="missing")
        p=folder/(day.isoformat()+".json")
        if now<eligible_at(day):
            item["status"]="awaiting_horizon"
        elif p.exists() or p.is_symlink():
            try:
                item=project(read_object(p),symbol,day,now,origin,cost)
            except (OSError,ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
                item["status"]="unavailable"
        out["days"].append(item)
    loaded=[d for d in out["days"] if d["status"]=="loaded"]
    out["status"]="loaded" if loaded else "no_observed_reports"
    out["day_status_counts"]=dict(Counter(d["status"] for d in out["days"]))
    if not loaded:
        return out
    try:
        out["summary"]=merge([d["summary"] for d in loaded])
        out["models"]=_merge_groups(loaded,"models")
        out["regimes"]=_merge_groups(loaded,"regimes")
        reasons,checks,failures=Counter(),Counter(),Counter()
        for d in loaded:
            reasons.update(d["rejection_reasons"])
            checks.update({k:v["checked"] for k,v in d["readiness"].items()})
            failures.update({k:v["failed"] for k,v in d["readiness"].items()})
        out.update(rejection_reasons=dict(reasons.most_common()),
                   readiness={k:dict(checked=n,failed=failures[k]) for k,n in sorted(checks.items())},
                   snapshots=sum(d["snapshots"] for d in loaded),
                   rejected_snapshots=sum(d["rejected_snapshots"] for d in loaded))
    except (ValueError,ArithmeticError):
        out.update(status="unavailable",summary=None,models={},regimes={},rejection_reasons={},readiness={})
    return out
