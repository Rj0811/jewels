"""Development-only evidence threshold selection and frozen shadow comparison."""
import argparse
from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from statistics import mean
import tempfile

from execution_feasibility import candidate_valid
from production_status import count, finite, flag_contract, read_object
from quality_validation import (MAX_CANDIDATES, COMPLETE, EVALUATED, outcome,
                                validate_settings as validate_window)
from signal_quality import VERSION, absent, recorded, verified

MODE="offline_shadow_quality_filter"
BASELINE="baseline"
MAX_BYTES=16*1024*1024
PLAN_KEYS={"thresholds","min_train_complete","min_holdout_complete","max_censor_rate",
           "min_scored_fraction","min_retention_fraction","min_mean_improvement_points",
           "min_total_improvement_points"}


def validate_plan(p):
    if not isinstance(p,dict) or set(p)!=PLAN_KEYS:raise ValueError("explicit threshold plan required")
    ts=p["thresholds"]
    if not isinstance(ts,list) or not 1<=len(ts)<=12 or any(type(t)!=int or not 1<=t<=100 for t in ts) or ts!=sorted(set(ts)):
        raise ValueError("require 1..12 unique ascending integer thresholds in 1..100")
    for k in ("min_train_complete","min_holdout_complete"):
        if type(p[k])!=int or not 1<=p[k]<=MAX_CANDIDATES:raise ValueError("invalid "+k)
    for k in ("max_censor_rate","min_scored_fraction","min_retention_fraction"):
        if not finite(p[k]) or not 0<=p[k]<=1:raise ValueError("invalid "+k)
    if p["max_censor_rate"]>=1 or min(p["min_scored_fraction"],p["min_retention_fraction"])<=0:
        raise ValueError("nonzero coverage and retention, censor rate below one required")
    for k in ("min_mean_improvement_points","min_total_improvement_points"):
        if not finite(p[k]) or p[k]<0:raise ValueError("invalid "+k)
    return p


def validate_settings(s,p):
    if not isinstance(s,dict) or set(s)!={"start","cutoff","end","horizon","max_gap","cost_points"}:
        raise ValueError("explicit window required")
    validate_window(dict(s,min_complete=p["min_train_complete"],max_censor_rate=p["max_censor_rate"]))
    return s


def policies(plan):
    return {BASELINE:None,**{f"score_{t}":t for t in plan["thresholds"]}}


def assess(candidates,threshold,end,minimum,plan,lookup):
    """Apply filter BEFORE one chronological overlap embargo; no reuse of baseline selection."""
    decisions={};labels=[];eligible_count=scored=0;next_start=0
    for c in candidates:
        seq=c["seq"];t=c["observed_ts"];deadline=c["label_available_ts"]
        if c["candidate"] is None:state="invalid"
        elif deadline>=end:state="purged_boundary"
        else:
            eligible_count+=1
            q=c["quality"];known=q["status"]=="scored"
            scored+=known
            if threshold is not None and not known:state="rejected_unscored"
            elif threshold is not None and q["score"]<threshold:state="rejected_below_threshold"
            elif t<next_start:state="skipped_overlap"
            else:
                next_start=deadline
                label=lookup(c);state=label["status"];labels.append(label)
        decisions[seq]=state
    counts=Counter(decisions.values());closed=[x for x in labels if x["status"] in COMPLETE]
    n=len(closed);attempted=len(labels);rate=counts["censored"]/attempted if attempted else None
    coverage=scored/eligible_count if eligible_count else None
    m=dict(candidates=len(candidates),eligible_candidates=eligible_count,scored_eligible=scored,score_coverage=coverage,
           attempted=attempted,complete=n,censored=counts["censored"],censor_rate=rate,
           invalid=counts["invalid"],purged_boundary=counts["purged_boundary"],skipped_overlap=counts["skipped_overlap"],
           rejected_unscored=counts["rejected_unscored"],rejected_below_threshold=counts["rejected_below_threshold"],
           targets=counts["target"],stops=counts["stop"],timeouts=counts["timeout"],
           positive_net=sum(x["net_points"]>0 for x in closed),
           observed_target_rate=counts["target"]/n if n else None,
           total_net_points=sum(x["net_points"] for x in closed) if n else None,
           mean_net_points=mean(x["net_points"] for x in closed) if n else None,
           evidence_minimum_met=n>=minimum and rate is not None and rate<=plan["max_censor_rate"])
    return m,decisions


def choose(development,plan):
    """Select on development alone; require improvement in mean AND total net points."""
    base=development[BASELINE];diagnostics={}
    base_ok=base["evidence_minimum_met"]
    coverage_ok=base["score_coverage"] is not None and base["score_coverage"]>=plan["min_scored_fraction"]
    for name,m in development.items():
        if name==BASELINE:continue
        retention=m["attempted"]/base["attempted"] if base["attempted"] else None
        dm=m["mean_net_points"]-base["mean_net_points"] if m["mean_net_points"] is not None and base["mean_net_points"] is not None else None
        dt=m["total_net_points"]-base["total_net_points"] if m["total_net_points"] is not None and base["total_net_points"] is not None else None
        reason=("baseline_evidence_unavailable" if not base_ok else "insufficient_score_coverage" if not coverage_ok else
                "insufficient_threshold_evidence" if not m["evidence_minimum_met"] else
                "retention_below_minimum" if retention is None or retention<plan["min_retention_fraction"] else
                "nonpositive_mean" if m["mean_net_points"]<=0 else
                "mean_improvement_below_minimum" if dm<=0 or dm<plan["min_mean_improvement_points"] else
                "total_improvement_below_minimum" if dt<plan["min_total_improvement_points"] else "eligible")
        diagnostics[name]=dict(reason=reason,retention_fraction=retention,mean_delta_points=dm,total_delta_points=dt)
    contenders=[k for k,d in diagnostics.items() if d["reason"]=="eligible"]
    # Prefer higher mean, then higher total, then less restrictive threshold.
    selected=min(contenders,key=lambda k:(-development[k]["mean_net_points"],-development[k]["total_net_points"],int(k.split("_")[1]))) if contenders else BASELINE
    reason=("development_only_improvement" if contenders else "baseline_evidence_unavailable" if not base_ok else
            "insufficient_score_coverage" if not coverage_ok else "no_qualifying_threshold")
    return dict(selected=selected,threshold=policies(plan)[selected],reason=reason,diagnostics=diagnostics)


def comparison(base,selected,base_decisions,selected_decisions,lookup,plan,candidates,changed):
    """Identify missed and avoided baseline outcomes, not hypothetical outcomes of all rejects."""
    b={k for k,v in base_decisions.items() if v in EVALUATED}
    a={k for k,v in selected_decisions.items() if v in EVALUATED}
    rejected={k for k in b-a if selected_decisions[k] in ("rejected_unscored","rejected_below_threshold")}
    index={c["seq"]:c for c in candidates}
    def results(keys):
        out=[lookup(index[k]) for k in sorted(keys)]
        closed=[r for r in out if r["status"] in COMPLETE]
        return dict(attempted=len(out),complete=len(closed),censored=len(out)-len(closed),
                    positive=sum(x["net_points"]>0 for x in closed),negative=sum(x["net_points"]<0 for x in closed),
                    zero=sum(x["net_points"]==0 for x in closed),
                    positive_points=sum(max(0,x["net_points"]) for x in closed),
                    negative_points=sum(min(0,x["net_points"]) for x in closed))
    qualified=base["evidence_minimum_met"] and selected["evidence_minimum_met"]
    coverage_ok=base["score_coverage"] is not None and base["score_coverage"]>=plan["min_scored_fraction"]
    retention=selected["attempted"]/base["attempted"] if base["attempted"] else None
    retention_ok=retention is not None and retention>=plan["min_retention_fraction"]
    delta=dict(mean_net_points=selected["mean_net_points"]-base["mean_net_points"],
               total_net_points=selected["total_net_points"]-base["total_net_points"],
               complete=selected["complete"]-base["complete"]) if qualified else None
    warning=bool(changed and (not qualified or not coverage_ok or not retention_ok or
                    delta["mean_net_points"]<=0 or delta["mean_net_points"]<plan["min_mean_improvement_points"]
                    or delta["total_net_points"]<plan["min_total_improvement_points"] or selected["mean_net_points"]<=0)) if changed else False
    return dict(delta=delta,evidence_minimum_met=bool(qualified and coverage_ok and retention_ok),
                score_coverage_met=coverage_ok,retention_fraction=retention,retention_met=retention_ok,
                deterioration_warning=warning,common_attempts=len(a&b),
                baseline_only_filter_rejections=results(rejected),
                baseline_only_overlap_displaced=results(b-a-rejected),
                newly_admitted=results(a-b))


def evaluate(candidates,s,plan,lookup,*,with_decisions=False):
    dev=[c for c in candidates if c["observed_ts"]<s["cutoff"]]
    hold=[c for c in candidates if c["observed_ts"]>=s["cutoff"]]
    grid=policies(plan)
    development={name:assess(dev,threshold,s["cutoff"],plan["min_train_complete"],plan,lookup)[0]
                 for name,threshold in grid.items()}
    selection=choose(development,plan)
    # Only after freezing selection do we request any holdout labels.
    base,bd=assess(hold,None,s["end"],plan["min_holdout_complete"],plan,lookup)
    changed=selection["selected"]!=BASELINE
    selected,sd=assess(hold,selection["threshold"],s["end"],plan["min_holdout_complete"],plan,lookup) if changed else (base,bd)
    comp=comparison(base,selected,bd,sd,lookup,plan,hold,changed)
    result=dict(development=development,selection=selection,holdout_baseline=base,holdout_selected=selected,
                holdout_comparison=comp)
    return (result,bd,sd) if with_decisions else result


def load_candidates(db,symbol,s):
    """Shared pinned-recording input for single and rolling shadow studies."""
    candidates=[];seen=set();duplicates=0;last=0
    prefix=db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE symbol=?",(symbol,)).fetchone()[0]
    raw_candidates=db.execute("SELECT seq,observed_ts,payload FROM events WHERE symbol=? AND kind='candidate' "
        "AND observed_ts>=? AND observed_ts<? ORDER BY seq LIMIT ?",(symbol,s["start"],s["end"],MAX_CANDIDATES+1)).fetchall()
    if len(raw_candidates)>MAX_CANDIDATES:raise ValueError("candidate limit exceeded; narrow window")
    for seq,t,raw in raw_candidates:
        if not finite(t) or t<last:raise ValueError("candidate observation order invalid")
        last=t;c=json.loads(raw)
        if not isinstance(c,dict):c={}
        valid=candidate_valid(c,t)
        key=(c["model"],c["side"],c["trigger_ts"]) if valid else None
        if valid and key in seen:duplicates+=1;continue
        if valid:seen.add(key)
        quality=recorded(db,symbol,seq,t,c) if valid else absent("invalid_candidate")
        candidates.append(dict(seq=seq,observed_ts=t,label_available_ts=t+s["horizon"]+2*s["max_gap"],
           candidate={k:c[k] for k in ("model","side","trigger_ts","observed_ts","entry_reference","stop_reference","target_reference")} if valid else None,quality=quality))
    return candidates,prefix,duplicates


def cached_lookup(db,symbol,s,cache):
    def lookup(c):
        seq=c["seq"]
        if seq not in cache:
            r=outcome(db,symbol,seq,c["candidate"],c["observed_ts"],c["label_available_ts"],s)
            cache[seq]=dict(seq=seq,status=r["status"],net_points=r["net_points"],exit_ts=r["exit_ts"])
        return cache[seq]
    return lookup


def run(path,symbol,settings,plan):
    p=validate_plan(plan);s=validate_settings(settings,p)
    if not isinstance(symbol,str) or not symbol.strip():raise ValueError("invalid symbol")
    cache={}
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:raise ValueError("database integrity failed")
        candidates,prefix,duplicates=load_candidates(db,symbol,s)
        evaluation=evaluate(candidates,s,p,cached_lookup(db,symbol,s,cache))
    return dict(schema_version=1,mode=MODE,symbol=symbol,score_version=VERSION,settings=s,plan=p,
                through_seq=prefix,duplicate_records=duplicates,candidates=candidates,
                labels=[cache[k] for k in sorted(cache)],evaluation=evaluation,execution_enabled=False,
                live_probability=None,live_trading_ready=False,completeness_verified=False)


def validate_evidence(r,s):
    """Revalidate saved compact candidates and labels; no file access."""
    if (r["score_version"]!=VERSION or r["completeness_verified"] is not False or
        not count(r["through_seq"]) or not count(r["duplicate_records"]) or
        len(r["candidates"])+r["duplicate_records"]>MAX_CANDIDATES or len(r["labels"])>MAX_CANDIDATES):raise ValueError
    last_seq=0;last_t=0;seen=set();index={}
    for c in r["candidates"]:
        seq,t=c["seq"],c["observed_ts"];candidate=c["candidate"];q=c["quality"]
        if (not count(seq) or not last_seq<seq<=r["through_seq"] or not finite(t) or t<last_t or
            not s["start"]<=t<s["end"] or c["label_available_ts"]!=t+s["horizon"]+2*s["max_gap"]):raise ValueError
        last_seq,last_t=seq,t;index[seq]=c
        if candidate is None:
            if q!=absent("invalid_candidate"):raise ValueError
        else:
            if not candidate_valid(candidate,t):raise ValueError
            key=(candidate["model"],candidate["side"],candidate["trigger_ts"])
            if key in seen:raise ValueError
            seen.add(key)
            if q["status"]=="scored":
                if verified(q,candidate)!=q or not 0<=q["score"]<=100:raise ValueError
            elif not isinstance(q.get("reason"),str) or q!=absent(q["reason"]):raise ValueError
    cache={}
    for label in r["labels"]:
        seq=label["seq"];c=index[seq];state=label["status"]
        if not count(seq) or seq in cache or c["candidate"] is None or state not in EVALUATED:raise ValueError
        if state in COMPLETE:
            if not finite(label["net_points"]) or not finite(label["exit_ts"]) or not c["observed_ts"]<label["exit_ts"]<=c["label_available_ts"]:raise ValueError
        elif label["net_points"] is not None or label["exit_ts"] is not None:raise ValueError
        cache[seq]=label
    return cache


def read_report(path,symbol):
    unavailable=dict(status="unavailable",execution_enabled=False)
    if path is None:return dict(unavailable,status="not_configured")
    path=Path(path)
    if not path.exists() and not path.is_symlink():return dict(unavailable,status="missing")
    try:
        r=read_object(path,max_bytes=MAX_BYTES);flag_contract(r,MODE,symbol)
        p=validate_plan(r["plan"]);s=validate_settings(r["settings"],p)
        cache=validate_evidence(r,s)
        requested=set()
        def lookup(c):
            requested.add(c["seq"]);return cache[c["seq"]]
        expected=evaluate(r["candidates"],s,p,lookup)
        if requested!=set(cache) or expected!=r["evaluation"]:raise ValueError
        return dict(status="ready",settings=s,plan=p,evaluation=expected,score_version=VERSION,
                    through_seq=r["through_seq"],duplicate_records=r["duplicate_records"],execution_enabled=False)
    except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError,OSError):return unavailable


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    src=parser.add_mutually_exclusive_group(required=True);src.add_argument("--config");src.add_argument("--db")
    parser.add_argument("--symbol",default="XAUTUSD");parser.add_argument("--out");parser.add_argument("--plan",required=True)
    for k in ("start","cutoff","end","cost-points"):parser.add_argument("--"+k,required=True,type=float)
    parser.add_argument("--horizon",type=float,default=3600);parser.add_argument("--max-gap",type=float,default=5)
    a=parser.parse_args()
    try:
        p=json.loads(Path(a.plan).read_text())
        if a.config:
            from automation_config import load
            cfg=load(a.config);path=cfg["recording"]["db"];symbol=cfg["symbol"]
            if a.symbol!="XAUTUSD":raise ValueError("config supplies symbol")
            out=Path(a.out) if a.out else cfg["work_dir"]/"shadow-filter.json"
        else:
            if not a.out:raise ValueError("--db requires --out")
            path,symbol,out=a.db,a.symbol,Path(a.out)
        if out.exists() or out.is_symlink():raise ValueError("choose a new output path")
        s={k:getattr(a,k) for k in ("start","cutoff","end","horizon","max_gap","cost_points")}
        r=run(path,symbol,s,p);raw=json.dumps(r,allow_nan=False,separators=(",",":"))
        if len(raw.encode())>MAX_BYTES:raise ValueError("report exceeds size cap")
        with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=out.parent,delete=False) as f:
            temp=Path(f.name)
            try:f.write(raw)
            except BaseException:
                f.close();temp.unlink(missing_ok=True);raise
        try:os.link(temp,out)
        finally:temp.unlink(missing_ok=True)
        print(json.dumps(r["evaluation"]))
    except (OSError,ValueError,TypeError,KeyError,ArithmeticError,sqlite3.Error) as e:parser.error(str(e))


if __name__=="__main__":main()
