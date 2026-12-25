"""Rolling development-only score threshold selection; offline shadow research."""
import argparse
from bisect import bisect_left
from collections import Counter,defaultdict
from contextlib import closing
import json
import math
import os
from pathlib import Path
import sqlite3
import tempfile

from production_status import finite,flag_contract,read_object
from quality_validation import COMPLETE,EVALUATED
from shadow_filter import (BASELINE,MAX_BYTES,validate_plan,validate_settings as validate_split,
                           load_candidates,cached_lookup,validate_evidence,evaluate as evaluate_split,policies)
from signal_quality import VERSION

MODE="offline_shadow_walk_forward"


def fold_plan(s,p):
    if not isinstance(s,dict) or set(s)!={"start","end","train_seconds","test_seconds","horizon","max_gap","cost_points","min_evidence_folds"}:
        raise ValueError("explicit rolling window required")
    for k in ("train_seconds","test_seconds","min_evidence_folds"):
        if type(s[k])!=int or s[k]<1:raise ValueError("invalid "+k)
    for k in ("start","end","horizon","max_gap","cost_points"):
        if not finite(s[k]):raise ValueError("invalid "+k)
    a,b=s["start"],s["end"];train,test=s["train_seconds"],s["test_seconds"]
    validate_split(dict(start=a,cutoff=a+train,end=b,horizon=s["horizon"],max_gap=s["max_gap"],cost_points=s["cost_points"]),p)
    if test<=s["horizon"]+2*s["max_gap"]:raise ValueError("holdout must exceed label horizon")
    n=math.floor((b-a-train)/test)
    if not 2<=n<=24 or not 2<=s["min_evidence_folds"]<=n:
        raise ValueError("require 2..24 full holdouts and explicit minimum evidence folds")
    return [dict(index=i+1,development_start=a+i*test,holdout_start=a+i*test+train,
                 holdout_end=a+i*test+train+test) for i in range(n)]


def metrics(rows,policy,plan):
    """Count the realized policy decisions, not a separate regime/model replay."""
    states=Counter(r[policy] for r in rows)
    closed=[r["label"]["net_points"] for r in rows if r[policy] in COMPLETE]
    n=len(closed);attempted=n+states["censored"]
    censor=states["censored"]/attempted if attempted else None
    total=math.fsum(closed) if n else None
    return dict(candidates=len(rows),attempted=attempted,complete=n,censored=states["censored"],
                purged_boundary=states["purged_boundary"],skipped_overlap=states["skipped_overlap"],
                invalid=states["invalid"],rejected_unscored=states["rejected_unscored"],
                rejected_below_threshold=states["rejected_below_threshold"],
                targets=states["target"],stops=states["stop"],timeouts=states["timeout"],
                positive_net=sum(x>0 for x in closed),censor_rate=censor,
                observed_target_rate=states["target"]/n if n else None,
                total_net_points=total,mean_net_points=total/n if n else None,
                sample_minimum_met=n>=plan["min_holdout_complete"] and censor is not None and censor<=plan["max_censor_rate"])


def compare_rows(rows,plan):
    b=metrics(rows,"baseline",plan);v=metrics(rows,"selected",plan)
    eligible=[r for r in rows if r["baseline"] not in ("invalid","purged_boundary")]
    scored=sum(r["scored"] for r in eligible)
    return dict(baseline=b,selected=v,scored_eligible=scored,eligible_candidates=len(eligible),
                score_coverage=scored/len(eligible) if eligible else None,
                mean_net_delta_points=v["mean_net_points"]-b["mean_net_points"] if v["complete"] and b["complete"] else None,
                total_net_delta_points=v["total_net_points"]-b["total_net_points"] if v["complete"] and b["complete"] else None)


def summarize(folds,rows,settings,plan,tail_candidates):
    chosen=[f["selection"]["selected"] for f in folds]
    qualified=[f for f in folds if f["holdout_comparison"]["evidence_minimum_met"]]
    changed=[f for f in folds if f["selection"]["selected"]!=BASELINE]
    changed_qualified=[f for f in changed if f["holdout_comparison"]["evidence_minimum_met"]]
    deteriorated=[f for f in changed_qualified if f["holdout_comparison"]["deterioration_warning"]]
    groups={}
    for key in ("model","regime","volatility"):
        buckets=defaultdict(list)
        for r in rows:buckets[r[key]].append(r)
        groups[key]={k:compare_rows(v,plan) for k,v in sorted(buckets.items())}
    return dict(planned_folds=len(folds),evidence_folds=len(qualified),
                minimum_evidence_folds_met=len(qualified)>=settings["min_evidence_folds"],
                all_folds_evidence_met=len(qualified)==len(folds),
                baseline_fallback_folds=chosen.count(BASELINE),threshold_selected_folds=len(changed),
                threshold_evidence_folds=len(changed_qualified),
                minimum_threshold_evidence_folds_met=len(changed_qualified)>=settings["min_evidence_folds"],
                threshold_insufficient_holdout_folds=len(changed)-len(changed_qualified),
                threshold_deterioration_folds=len(deteriorated),
                threshold_improvement_folds=len(changed_qualified)-len(deteriorated),
                selection_counts={k:chosen.count(k) for k in policies(plan)},
                adjacent_selection_changes=sum(a!=b for a,b in zip(chosen,chosen[1:])),
                same_selection_fraction=(sum(a==b for a,b in zip(chosen,chosen[1:]))/(len(chosen)-1)),
                threshold_changes_between_nonbaseline_folds=sum(a!=b and BASELINE not in (a,b) for a,b in zip(chosen,chosen[1:])),
                mean_fold_delta_points=math.fsum(f["holdout_comparison"]["delta"]["mean_net_points"] for f in folds)/len(folds)
                    if len(qualified)==len(folds) else None,
                unused_tail_seconds=settings["end"]-folds[-1]["holdout_end"],unused_tail_candidates=tail_candidates,
                pooled_holdout=compare_rows(rows,plan),holdout_groups=groups)


def evaluate(candidates,s,p,lookup,progress=None):
    """Each holdout is unique; earlier holdouts can enter subsequent development."""
    planned=fold_plan(s,p)
    ts=[c["observed_ts"] for c in candidates]
    folds=[];pooled=[];seen=set()
    notify=progress or (lambda msg:None)
    for f in planned:
        a,b,c=(f[k] for k in ("development_start","holdout_start","holdout_end"))
        start,split,end=(bisect_left(ts,t) for t in (a,b,c))
        notify(f"Fold {f['index']}/{len(planned)}: development grid and frozen holdout")
        split_settings=dict(start=a,cutoff=b,end=c,horizon=s["horizon"],max_gap=s["max_gap"],cost_points=s["cost_points"])
        e,base,selected=evaluate_split(candidates[start:end],split_settings,p,lookup,with_decisions=True)
        folds.append(dict(f,**e))
        # Attribute exactly what the two actual chronological policies attempted.
        # Never simulate a separate stream by regime or model.
        for item in candidates[split:end]:
            seq=item["seq"]
            if seq in seen:raise ValueError("duplicate holdout candidate")
            seen.add(seq);q=item["quality"];known=q["status"]=="scored";inp=q["inputs"] if known else {}
            bd,sd=base[seq],selected[seq]
            label=lookup(item) if bd in EVALUATED or sd in EVALUATED else None
            pooled.append(dict(seq=seq,model=item["candidate"]["model"] if item["candidate"] else "unknown",
                               regime=inp.get("regime","unknown"),volatility=inp.get("volatility","unknown"),
                               scored=known,baseline=bd,selected=sd,label=label))
    tail=len(candidates)-bisect_left(ts,planned[-1]["holdout_end"])
    return dict(folds=folds,summary=summarize(folds,pooled,s,p,tail))


def run(path,symbol,settings,plan,progress=None):
    p=validate_plan(plan);fold_plan(settings,p)
    if not isinstance(symbol,str) or not symbol.strip():raise ValueError("invalid symbol")
    cache={}
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:raise ValueError("database integrity failed")
        candidates,prefix,duplicates=load_candidates(db,symbol,settings)
        evaluation=evaluate(candidates,settings,p,cached_lookup(db,symbol,settings,cache),progress)
    return dict(schema_version=1,mode=MODE,symbol=symbol,score_version=VERSION,settings=settings,plan=p,
                through_seq=prefix,duplicate_records=duplicates,candidates=candidates,labels=[cache[k] for k in sorted(cache)],
                evaluation=evaluation,execution_enabled=False,live_probability=None,live_trading_ready=False,completeness_verified=False)


def read_report(path,symbol):
    unavailable=dict(status="unavailable",execution_enabled=False)
    if path is None:return dict(unavailable,status="not_configured")
    path=Path(path)
    if not path.exists() and not path.is_symlink():return dict(unavailable,status="missing")
    try:
        r=read_object(path,max_bytes=MAX_BYTES);flag_contract(r,MODE,symbol)
        p=validate_plan(r["plan"]);s=r["settings"];fold_plan(s,p)
        cache=validate_evidence(r,s);requested=set()
        def lookup(c):
            requested.add(c["seq"]);return cache[c["seq"]]
        e=evaluate(r["candidates"],s,p,lookup)
        if requested!=set(cache) or e!=r["evaluation"]:raise ValueError("evaluation mismatch")
        return dict(status="ready",settings=s,plan=p,evaluation=e,score_version=VERSION,
                    through_seq=r["through_seq"],duplicate_records=r["duplicate_records"],execution_enabled=False)
    except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError,OSError):return unavailable


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    src=parser.add_mutually_exclusive_group(required=True);src.add_argument("--config");src.add_argument("--db")
    parser.add_argument("--symbol",default="XAUTUSD");parser.add_argument("--out");parser.add_argument("--plan",required=True)
    for k in ("start","end","cost-points"):parser.add_argument("--"+k,required=True,type=float)
    for k in ("train-seconds","test-seconds"):parser.add_argument("--"+k,required=True,type=int)
    parser.add_argument("--horizon",type=float,default=3600);parser.add_argument("--max-gap",type=float,default=5)
    parser.add_argument("--min-evidence-folds",type=int,default=2)
    a=parser.parse_args()
    try:
        p=json.loads(Path(a.plan).read_text())
        if a.config:
            from automation_config import load
            cfg=load(a.config);path=cfg["recording"]["db"];symbol=cfg["symbol"]
            if a.symbol!="XAUTUSD":raise ValueError("config supplies symbol")
            out=Path(a.out) if a.out else cfg["work_dir"]/"shadow-walk-forward.json"
        else:
            if not a.out:raise ValueError("--db requires --out")
            path,symbol,out=a.db,a.symbol,Path(a.out)
        if out.exists() or out.is_symlink():raise ValueError("choose a new output path")
        s={k:getattr(a,k) for k in ("start","end","train_seconds","test_seconds","horizon","max_gap","cost_points","min_evidence_folds")}
        import sys
        r=run(path,symbol,s,p,progress=lambda m:print(m,file=sys.stderr,flush=True))
        raw=json.dumps(r,allow_nan=False,separators=(",",":"))
        if len(raw.encode())>MAX_BYTES:raise ValueError("report exceeds size cap")
        with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=out.parent,delete=False) as f:
            temp=Path(f.name)
            try:f.write(raw)
            except BaseException:
                f.close();temp.unlink(missing_ok=True);raise
        try:os.link(temp,out)
        finally:temp.unlink(missing_ok=True)
        print(json.dumps(r["evaluation"]["summary"]))
    except (OSError,ValueError,TypeError,KeyError,ArithmeticError,sqlite3.Error) as e:parser.error(str(e))


if __name__=="__main__":main()
