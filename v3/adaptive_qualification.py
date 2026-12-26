"""Development-only discovery rule selection and retrospective holdout qualification.

The common opportunity schedule is fixed before outcomes are read. A skipped
opportunity contributes zero to the paired score; it is not treated as a fill.
Nothing in this module is imported by runtime or writes trading configuration.
"""
import argparse
from collections import defaultdict
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
from statistics import mean

from journal import writer_lease
from opportunity_review import (REPORT_FILE as SOURCE_FILE, validate_review, midnight,
                                PURGE_SECONDS, MAX_DAYS)
from production_status import read_object, finite, count
from signal_analytics import IST, HORIZON
from structure_analytics import COMPLETE
from structure_discovery import VERSION

MODE = "adaptive_discovery_qualification_v1"
REPORT_FILE = "adaptive-qualification.json"
HISTORY_DIR = "adaptive-qualification-history"
BASELINE = "all_discovery"
POLICIES = (BASELINE,"raid_reversal_only","net_rr_at_least_3","aligned_5m_and_15m")
# Prespecified research gates. No per-run optimization of thresholds.
PLAN = dict(min_complete=30,min_days=3,min_retention=.25,max_unresolved=.10,
            min_improvement_r=.02,stress_r=.10,min_positive_day_fraction=2/3,
            embargo_seconds=PURGE_SECONDS)


def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def features(p):
    direction="bullish" if p["side"]=="BUY" else "bearish"
    rr=p.get("estimated_net_rr")
    if not finite(rr) or rr<2:
        raise ValueError("missing or invalid discovery reward/risk")
    return dict(raid_reversal_only=bool(p.get("raid")),
                net_rr_at_least_3=rr>=3,
                aligned_5m_and_15m=all(p.get("biases",{}).get(tf)==direction for tf in ("5m","15m")))


def common_sample(part,cost):
    """Select first opportunity per fixed horizon, before inspecting outcomes."""
    rows=[r for r in part["rows"] if r["source"]=="discovery"]
    rows.sort(key=lambda r:(r["recorded_ts"],r["seq"],r["candidate"]["model"],r["candidate"]["side"]))
    sample=[]
    purged=overlap=0
    next_allowed=part["start"]
    for r in rows:
        ts=r["recorded_ts"]
        if ts+PURGE_SECONDS>=part["end"]:
            if r["status"]!="purged_boundary":
                raise ValueError("unpurged source boundary")
            purged+=1
            continue
        if r["status"]=="purged_boundary":
            raise ValueError("unexpected source purge")
        if ts<next_allowed:
            overlap+=1
            continue
        # Reserve window regardless of result and even if a variant skips it.
        next_allowed=ts+PURGE_SECONDS
        p=r["candidate"]
        if p.get("version")!=VERSION or p.get("execution_enabled") is not False or p.get("live_probability") is not None:
            raise ValueError("invalid discovery research flags")
        fs=features(p)
        direction=1 if p["side"]=="BUY" else -1
        reference_risk=direction*(p["entry_reference"]-p["stop_reference"])
        reference_reward=direction*(p["target_reference"]-p["entry_reference"])
        if (not math.isclose(p["estimated_net_rr"],(reference_reward-cost)/(reference_risk+cost),rel_tol=1e-9,abs_tol=1e-8)
                or ("cost_points" in p and p["cost_points"]!=cost)):
            raise ValueError("inconsistent discovery reference reward/risk")
        net_r=None
        if r["status"] in COMPLETE:
            entry,exit_price=r["entry"],r["exit_price"]
            entry_ts,exit_ts=r["entry_ts"],r["exit_ts"]
            if not all(finite(x) for x in (entry,exit_price,entry_ts,exit_ts,r["net_points"])):
                raise ValueError("invalid completed quote outcome")
            risk=direction*(entry-p["stop_reference"])
            reward=direction*(p["target_reference"]-entry)
            if (min(entry,exit_price,risk,reward)<=0 or not ts<entry_ts<=exit_ts<=ts+PURGE_SECONDS
                    or (reward-cost)/(risk+cost)<2 or
                    not math.isclose(r["net_points"],direction*(exit_price-entry)-cost,rel_tol=1e-9,abs_tol=1e-8)):
                raise ValueError("inconsistent completed discovery outcome")
            if (r["status"]=="target" and direction*(exit_price-p["target_reference"])<0
                    or r["status"]=="stop" and direction*(exit_price-p["stop_reference"])>0
                    or r["status"]=="timeout" and exit_ts-entry_ts<HORIZON):
                raise ValueError("inconsistent completed outcome status")
            net_r=r["net_points"]/(risk+cost)
        sample.append(dict(ts=ts,seq=r["seq"],status=r["status"],net_r=net_r,features=fs))
    return dict(total_candidates=len(rows),purged=purged,skipped_overlap=overlap,rows=sample)


def drawdown(values):
    total=peak=worst=0.0
    for v in values:
        total+=v
        peak=max(peak,total)
        worst=max(worst,peak-total)
    return worst


def ratio(a,b):
    return a/b if b else None


def evaluate(sample,policy):
    rows=sample["rows"]
    chosen=lambda r:policy==BASELINE or r["features"][policy]
    complete=[r for r in rows if r["status"] in COMPLETE]
    selected=[r for r in rows if chosen(r)]
    selected_complete=[r for r in complete if chosen(r)]
    # Common completed denominator. Unresolved samples are separately gated,
    # not imputed as profits, losses or zero-return trades.
    base=[r["net_r"] for r in complete]
    challenger=[r["net_r"] if chosen(r) else 0.0 for r in complete]
    stress=PLAN["stress_r"]
    base_stress=[v-stress for v in base]
    challenger_stress=[r["net_r"]-stress if chosen(r) else 0.0 for r in complete]
    delta=[a-b for a,b in zip(challenger,base)]
    stressed_delta=[a-b for a,b in zip(challenger_stress,base_stress)]
    daily=defaultdict(list)
    for r,d,sd in zip(complete,delta,stressed_delta):
        day=datetime.fromtimestamp(r["ts"],IST).date().isoformat()
        daily[day].append((d,sd))
    daily_rows={day:dict(complete=len(vals),delta_r=math.fsum(v[0] for v in vals),
                       stressed_delta_r=math.fsum(v[1] for v in vals)) for day,vals in sorted(daily.items())}
    day_values=[x["delta_r"] for x in daily_rows.values()]
    stressed_days=[x["stressed_delta_r"] for x in daily_rows.values()]
    total_delta=math.fsum(delta)
    total_stressed_delta=math.fsum(stressed_delta)
    selected_r=[r["net_r"] for r in selected_complete]
    out=dict(policy=policy,sample_count=len(rows),complete=len(complete),selected_count=len(selected),
             selected_complete=len(selected_complete),unresolved_fraction=ratio(len(rows)-len(complete),len(rows)),
             selected_unresolved_fraction=ratio(len(selected)-len(selected_complete),len(selected)),
             retention=ratio(len(selected_complete),len(complete)),days=len(daily_rows),
             selected_days=len({datetime.fromtimestamp(r["ts"],IST).date() for r in selected_complete}),
             baseline_mean_r=mean(base) if base else None,selected_mean_r=mean(selected_r) if selected_r else None,
             selected_stressed_mean_r=mean(v-stress for v in selected_r) if selected_r else None,
             paired_mean_delta_r=ratio(total_delta,len(complete)),
             paired_stressed_delta_r=ratio(total_stressed_delta,len(complete)),
             baseline_drawdown_r=drawdown(base),selected_drawdown_r=drawdown(challenger),
             positive_day_fraction=ratio(sum(x>0 for x in day_values),len(day_values)),
             leave_one_day_out_positive=bool(len(day_values)>=2 and all(total_delta-v>1e-10 for v in day_values)
                 and all(total_stressed_delta-v>1e-10 for v in stressed_days)),
             daily=daily_rows)
    def ge(k,v):
        return out[k] is not None and out[k]>=v
    def le(k,v):
        return out[k] is not None and out[k]<=v
    out["gates"]={
        "baseline_sample":out["complete"]>=PLAN["min_complete"],
        "selected_sample":out["selected_complete"]>=PLAN["min_complete"],
        "baseline_days":out["days"]>=PLAN["min_days"],
        "selected_days":out["selected_days"]>=PLAN["min_days"],
        "baseline_unresolved":le("unresolved_fraction",PLAN["max_unresolved"]),
        "selected_unresolved":le("selected_unresolved_fraction",PLAN["max_unresolved"]),
        "retention":ge("retention",PLAN["min_retention"]),
        "positive_stressed_expectancy":out["selected_stressed_mean_r"] is not None and out["selected_stressed_mean_r"]>0,
        "paired_improvement":ge("paired_mean_delta_r",PLAN["min_improvement_r"]),
        "stressed_paired_improvement":ge("paired_stressed_delta_r",PLAN["min_improvement_r"]),
        "drawdown_not_worse":out["selected_drawdown_r"]<=out["baseline_drawdown_r"]+1e-10,
        "daily_stability":ge("positive_day_fraction",PLAN["min_positive_day_fraction"]),
        "leave_one_day_out":out["leave_one_day_out_positive"],
    }
    out["passes"]=all(out["gates"].values())
    return out


def validate_sample(sample,lo,hi):
    rows=sample["rows"]
    if not isinstance(rows,list) or len(rows)>MAX_DAYS*24:
        raise ValueError("invalid bounded sample")
    if any(not count(sample[k]) for k in ("total_candidates","purged","skipped_overlap")) or sample["total_candidates"]!=len(rows)+sample["purged"]+sample["skipped_overlap"]:
        raise ValueError("inconsistent sample counts")
    next_allowed=lo
    for r in rows:
        if (not finite(r["ts"]) or not next_allowed<=r["ts"] or r["ts"]+PURGE_SECONDS>=hi
                or not count(r["seq"]) or r["seq"]==0 or r["status"] not in COMPLETE|{"pending","censored","invalid_entry"}
                or set(r["features"])!=set(POLICIES)-{BASELINE} or any(type(v)!=bool for v in r["features"].values())
                or (not finite(r["net_r"]) if r["status"] in COMPLETE else r["net_r"] is not None)):
            raise ValueError("invalid sample row")
        next_allowed=r["ts"]+PURGE_SECONDS


def select_development(sample):
    comparisons={p:evaluate(sample,p) for p in POLICIES if p!=BASELINE}
    qualified=[p for p in comparisons if comparisons[p]["passes"]]
    selected=min(qualified,key=lambda p:(-comparisons[p]["paired_mean_delta_r"],p)) if qualified else None
    return selected,comparisons


def derive(development,holdout,*,selected=None):
    choice,comparisons=select_development(development)
    if selected is not None and selected!=choice:
        raise ValueError("selection mismatch")
    if choice is None:
        if holdout is not None:
            raise ValueError("holdout must remain unevaluated without development selection")
        return dict(status="no_development_proposal",selected_policy=None,development=comparisons,holdout=None)
    if holdout is None:
        raise ValueError("missing selected holdout evidence")
    result=evaluate(holdout,choice)
    return dict(status="eligible_for_prospective_shadow_review" if result["passes"] else "holdout_rejected",
                selected_policy=choice,development=comparisons,holdout=result)


def qualify(source,symbol):
    validate_review(source,symbol)
    if (not finite(source["cost_points"]) or source["cost_points"]<0 or
            not finite(source["tick"]) or source["tick"]<=0 or not count(source["source_end_seq"])
            or source["purge_seconds"]!=PURGE_SECONDS):
        raise ValueError("invalid source settings")
    # Development selection occurs BEFORE constructing holdout evidence.
    development=common_sample(source["partitions"]["development"],source["cost_points"])
    choice,_=select_development(development)
    holdout=common_sample(source["partitions"]["holdout"],source["cost_points"]) if choice else None
    validate_sample(development,source["partitions"]["development"]["start"],source["partitions"]["development"]["end"])
    if holdout is not None:
        validate_sample(holdout,source["partitions"]["holdout"]["start"],source["partitions"]["holdout"]["end"])
    evidence=dict(development=development,holdout=holdout)
    return dict(schema_version=1,mode=MODE,symbol=symbol,source_sha256=digest(source),
                source_end_seq=source["source_end_seq"],discovery_version=VERSION,plan=dict(PLAN),
                start_date=source["start_date"],cutoff_date=source["cutoff_date"],end_date_exclusive=source["end_date_exclusive"],
                cost_points=source["cost_points"],tick=source["tick"],evidence=evidence,
                **derive(development,holdout,selected=choice),completeness_verified=False,
                retrospective_holdout=True,previous_external_holdout_use_unverified=True,
                execution_enabled=False,live_probability=None,automatic_promotion=False)


def validate_report(r,symbol):
    if (r["schema_version"]!=1 or r["mode"]!=MODE or r["symbol"]!=symbol or r["discovery_version"]!=VERSION
            or r["plan"]!=PLAN or r["execution_enabled"] is not False or r["live_probability"] is not None
            or r["automatic_promotion"] is not False or r["completeness_verified"] is not False
            or r["retrospective_holdout"] is not True or r["previous_external_holdout_use_unverified"] is not True
            or not isinstance(r["source_sha256"],str) or len(r["source_sha256"])!=64
            or any(c not in "0123456789abcdef" for c in r["source_sha256"])
            or not finite(r["cost_points"]) or r["cost_points"]<0 or not finite(r["tick"]) or r["tick"]<=0
            or not count(r["source_end_seq"])):
        raise ValueError("incompatible qualification")
    lo,cut,hi=map(midnight,(r["start_date"],r["cutoff_date"],r["end_date_exclusive"]))
    if not lo<cut<hi or hi-lo>MAX_DAYS*86400:
        raise ValueError("invalid qualification window")
    evidence=r["evidence"]
    validate_sample(evidence["development"],lo,cut)
    if evidence["holdout"] is not None:
        validate_sample(evidence["holdout"],cut,hi)
    expected=derive(evidence["development"],evidence["holdout"])
    if any(r[k]!=v for k,v in expected.items()):
        raise ValueError("qualification aggregates disagree")
    return r


def read_report(directory,symbol):
    unavailable=dict(status="unavailable",execution_enabled=False,live_probability=None)
    if directory is None:
        return dict(unavailable,status="not_configured")
    path=Path(directory)/REPORT_FILE
    if not path.exists() and not path.is_symlink():
        return dict(unavailable,status="missing")
    try:
        r=validate_report(read_object(path),symbol)
        # Show summaries, not all evidence records.
        r["sample_counts"]={k:{x:v[x] for x in ("total_candidates","purged","skipped_overlap")} if v is not None else None
                            for k,v in r.pop("evidence").items()}
        return r
    except (OSError,ValueError,KeyError,TypeError,OverflowError,AttributeError):
        return unavailable


def publish(source,symbol,root):
    """Serialize qualification runs; refuse a different run reusing local holdout."""
    from research_runner import write_json
    root=Path(root)
    root.mkdir(parents=True,exist_ok=True)
    history=root/HISTORY_DIR
    if history.is_symlink():
        raise ValueError("invalid history directory")
    history.mkdir(exist_ok=True)
    destination=root/REPORT_FILE
    with writer_lease(str(root/"adaptive-qualification")):
        if destination.exists() or destination.is_symlink():
            validate_report(read_object(destination),symbol)
        validate_review(source,symbol)
        fingerprint=digest(source)
        archive=history/(fingerprint+".json")
        if archive.exists() or archive.is_symlink():
            prior=validate_report(read_object(archive),symbol)
            if prior["source_sha256"]!=fingerprint:
                raise ValueError("qualification evidence conflict")
            write_json(destination,prior)
            return prior
        cut,end=map(midnight,(source["cutoff_date"],source["end_date_exclusive"]))
        # Before evaluating any challenger on holdout, check local reservations.
        choice,_=select_development(common_sample(source["partitions"]["development"],source["cost_points"]))
        if choice is not None:
            for path in sorted(history.glob("*.json")):
                prior=validate_report(read_object(path),symbol)
                if prior["holdout"] is None:
                    continue
                prior_cut,prior_end=map(midnight,(prior["cutoff_date"],prior["end_date_exclusive"]))
                if max(cut,prior_cut)<min(end,prior_end):
                    raise ValueError("holdout overlaps previously evaluated local experiment; use a new holdout window")
        report=validate_report(qualify(source,symbol),symbol)
        write_json(archive,report)
        write_json(destination,report)
        return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--config",help="Read previous opportunity-review.json from configured automation work directory")
    g.add_argument("--review",help="Full saved opportunity-review.json")
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--work-dir",help="Output directory for --review (default source directory)")
    a=p.parse_args()
    try:
        if a.config:
            if a.work_dir:
                p.error("--config uses its configured work directory")
            from automation_config import load
            config=load(a.config)
            root=config["work_dir"]
            path=root/SOURCE_FILE
            symbol=config["symbol"]
        else:
            path=Path(a.review)
            root=Path(a.work_dir) if a.work_dir else path.parent
            symbol=a.symbol
        source=read_object(path,max_bytes=64*1024*1024)
        report=publish(source,symbol,root)
        print(json.dumps(dict(status=report["status"],selected_policy=report["selected_policy"],
                              output=str(root/REPORT_FILE),execution_enabled=False),indent=2))
    except (OSError,ValueError,KeyError,TypeError,OverflowError) as exc:
        p.error(str(exc))


if __name__=="__main__":
    main()
