"""Prespecified entry-parameter research with development-only selection."""
import argparse
from contextlib import closing
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile

from production_status import finite, count, read_object, flag_contract
from research_replay import replay_connection, _events
from walk_forward import _settings, _prepare_segments, _evaluate_window, _span_seconds, _quote
from evidence import RESEARCH_DEFAULTS, research_settings

BASELINE="baseline"
MODE="offline_parameter_sensitivity"
PARAMETERS=("target","stop","min_delta_fraction","min_depth_imbalance","min_stack_count","max_event_age")
METRICS=("total","complete","censored","targets","stops","timeouts","observed_target_rate","mean_net_points","mean_mfe","mean_mae")
FLOW_METRICS=("completed_max_drawdown_points",)
PLAN_KEYS={"baseline","variants","selection_cost_points","outcome_cost_points","train_seconds","test_seconds",
           "horizon","max_gap","cadence","min_train_complete","min_test_complete","max_censor_rate",
           "min_span_fraction","min_improvement_points","near_best_points"}


def parse_plan(plan):
    if not isinstance(plan,dict) or set(plan)!=PLAN_KEYS:
        raise ValueError("explicit prespecified plan required")
    for k in ("train_seconds","test_seconds","min_train_complete","min_test_complete"):
        if type(plan[k])!=int or plan[k]<1:
            raise ValueError("invalid "+k)
    for k in ("selection_cost_points","outcome_cost_points","min_improvement_points","near_best_points"):
        if not finite(plan[k]) or plan[k]<0:
            raise ValueError("invalid "+k)
    for k in ("horizon","max_gap","cadence","min_span_fraction"):
        if not finite(plan[k]) or plan[k]<=0:
            raise ValueError("invalid "+k)
    if (plan["max_gap"]>5 or plan["min_span_fraction"]>1 or
        not finite(plan["max_censor_rate"]) or not 0<=plan["max_censor_rate"]<1 or
        min(plan["train_seconds"],plan["test_seconds"])<=plan["horizon"]+2*plan["max_gap"]):
        raise ValueError("invalid span, censoring or horizon settings")
    if not isinstance(plan["variants"],dict) or not 1<=len(plan["variants"])<=12 or BASELINE in plan["variants"]:
        raise ValueError("require 1..12 uniquely named variants")
    policies={BASELINE:plan["baseline"],**plan["variants"]}
    seen=set()
    for name,p in policies.items():
        if not isinstance(name,str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}",name):
            raise ValueError("invalid variant name")
        if not isinstance(p,dict) or not set(PARAMETERS)<=set(p)<=set(PARAMETERS)|set(RESEARCH_DEFAULTS):
            raise ValueError("explicit parameter set required: "+name)
        if (any(not finite(p[k]) for k in PARAMETERS) or min(p["target"],p["stop"])<=0 or
            not 0<=p["min_delta_fraction"]<=1 or not 0<=p["min_depth_imbalance"]<=1 or
            type(p["min_stack_count"])!=int or not 1<=p["min_stack_count"]<=10 or
            not 0<p["max_event_age"]<=300):
            raise ValueError("invalid or unsafe parameter set: "+name)
        cost=plan["selection_cost_points"]
        if (p["target"]-cost)/(p["stop"]+cost)<2:
            raise ValueError("selection reward/risk below minimum: "+name)
        evidence_settings=research_settings({k:v for k,v in p.items() if k in RESEARCH_DEFAULTS})
        key=tuple(p[k] for k in PARAMETERS)+tuple(evidence_settings[k] for k in RESEARCH_DEFAULTS)
        if key in seen:
            raise ValueError("duplicate parameter set")
        seen.add(key)
    return policies


def metric_keys(plan):
    return METRICS+FLOW_METRICS if any(set(p)&set(RESEARCH_DEFAULTS) for p in (plan["baseline"],*plan["variants"].values())) else METRICS


def fold_plan(start,end,plan):
    if not finite(start) or not finite(end) or not 0<start<end or end-start>31*86400:
        raise ValueError("require a prespecified window of at most 31 days")
    n,_=_settings(start,end,plan["train_seconds"],plan["test_seconds"],plan["horizon"],
                  plan["max_gap"],plan["outcome_cost_points"],plan["min_train_complete"])
    if n>24:
        raise ValueError("at most 24 complete holdout folds")
    train,test=plan["train_seconds"],plan["test_seconds"]
    return [dict(index=i+1,development_start=start+i*test,holdout_start=start+i*test+train,
                 holdout_end=start+i*test+train+test) for i in range(n)]


def status_for(metrics,minimum,plan):
    if metrics["complete"]<minimum:
        return "insufficient_sample"
    if metrics["censored"]/metrics["total"]>plan["max_censor_rate"]:
        return "excess_censoring"
    return "evaluated"


def assess(prepared,start,end,minimum,plan):
    first=min((s["first_observed"] for s in prepared),default=math.inf)
    last=max((s["last_observed"] for s in prepared),default=-math.inf)
    span=_span_seconds(prepared,start,end)/(end-start)
    if start<first or end>last or span<plan["min_span_fraction"]:
        return dict(status="insufficient_span",span_fraction=span,metrics=None)
    summary,_,_,_=_evaluate_window(prepared,start,end,horizon=plan["horizon"],max_gap=plan["max_gap"],
        cost_points=plan["outcome_cost_points"],embargo=plan["horizon"]+2*plan["max_gap"],min_samples=minimum,tracked=False)
    metrics={k:summary["overall"][k] for k in metric_keys(plan)}
    return dict(status=status_for(metrics,minimum,plan),span_fraction=span,metrics=metrics,
                **{k:summary[k] for k in ("candidate_count","purged_boundary","skipped_overlap")})


def choose(development,plan):
    """Only development rows enter this function; ties and incomplete sets stay conservative."""
    scores={k:v["metrics"]["mean_net_points"] for k,v in development.items() if v["status"]=="evaluated"}
    if BASELINE not in scores:
        return dict(selected=None,reason="baseline_development_unavailable",scores=scores,near_best=[])
    best=max(scores.values())
    near=sorted(k for k,v in scores.items() if best-v<=plan["near_best_points"])
    if len(scores)!=len(development):
        return dict(selected=BASELINE,reason="incomplete_development_comparison",scores=scores,near_best=near)
    contenders=[k for k,v in scores.items() if k!=BASELINE and v>0 and v>scores[BASELINE]
                and v-scores[BASELINE]>=plan["min_improvement_points"]]
    chosen=sorted(contenders,key=lambda k:(-scores[k],k))[0] if contenders else BASELINE
    return dict(selected=chosen,reason="development_only_improvement" if contenders else "baseline_retained",
                scores=scores,near_best=near)


def delta(selected,base):
    if selected is None or selected["status"]!="evaluated" or base["status"]!="evaluated":
        return None
    a,b=selected["metrics"],base["metrics"]
    return dict(mean_net_points=a["mean_net_points"]-b["mean_net_points"],
                target_rate=a["observed_target_rate"]-b["observed_target_rate"],
                complete_count=a["complete"]-b["complete"])


def summarize(folds):
    pairs=[f for f in folds if f["holdout_delta"] is not None]
    return dict(planned_folds=len(folds),paired_folds=len(pairs),all_paired_evaluated=len(pairs)==len(folds),
                variants_selected=sum(f["selection"]["selected"] not in (None,BASELINE) for f in folds),
                baseline_fallbacks=sum(f["selection"]["reason"]=="incomplete_development_comparison" for f in folds),
                no_selection_folds=sum(f["selection"]["selected"] is None for f in folds),
                deterioration_warnings=sum(f["deterioration_warning"] for f in folds),
                mean_fold_holdout_delta_points=(math.fsum(f["holdout_delta"]["mean_net_points"] for f in pairs)/len(pairs)
                                                 if pairs and len(pairs)==len(folds) else None))


def prepare_policies(segments,policies):
    segments=list(segments)
    prepared={}
    for name in policies:
        # Quotes are identical for all policies. Validate/index that potentially
        # large stream once, then share it read-only across candidate sets.
        prepared[name],_=_prepare_segments([dict(first_observed=s["first_observed"],last_observed=s["last_observed"],
                                                 quotes=s["quotes"] if name==BASELINE else [],
                                                 candidates=s["parameters"][name]) for s in segments])
        if name!=BASELINE:
            for candidate_segment,quote_segment in zip(prepared[name],prepared[BASELINE]):
                if any(candidate_segment[k]!=quote_segment[k] for k in ("first_observed","last_observed")):
                    raise ValueError("variant segment misalignment")
                candidate_segment["quotes"]=quote_segment["quotes"]
                candidate_segment["quote_times"]=quote_segment["quote_times"]
    return prepared


def evaluate(segments,plan,start,end,progress=None):
    policies=parse_plan(plan)
    folds=fold_plan(start,end,plan)
    prepared=prepare_policies(segments,policies)
    results=[]
    notify=progress or (lambda m:None)
    for f in folds:
        notify("Fold "+str(f["index"])+" development")
        a,b,c=f["development_start"],f["holdout_start"],f["holdout_end"]
        development={k:assess(v,a,b,plan["min_train_complete"],plan) for k,v in prepared.items()}
        selection=choose(development,plan)
        chosen=selection["selected"]
        # No non-selected variant's holdout is evaluated or available to choose().
        notify("Fold "+str(f["index"])+" frozen holdout")
        baseline=assess(prepared[BASELINE],b,c,plan["min_test_complete"],plan)
        selected=None if chosen is None else baseline if chosen==BASELINE else assess(prepared[chosen],b,c,plan["min_test_complete"],plan)
        d=delta(selected,baseline)
        warning=bool(chosen not in (None,BASELINE) and d is not None and d["mean_net_points"]<=0)
        results.append(dict(f,development=development,selection=selection,holdout_baseline=baseline,
                            holdout_selected=selected,holdout_delta=d,deterioration_warning=warning))
    return results


def load_segments(path,symbol,tick,plan):
    policies=parse_plan(plan)
    if not isinstance(symbol,str) or not symbol.strip() or not finite(tick) or tick<=0:
        raise ValueError("invalid symbol or tick")
    variants={k:dict(v,cost_points=plan["selection_cost_points"]) for k,v in policies.items()}
    base=plan["baseline"]
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("BEGIN")
        replay=replay_connection(db,symbol,tick,cadence=plan["cadence"],segments=True,
              strategy_settings=dict(target=base["target"],stop=base["stop"],cost_points=plan["selection_cost_points"]),
              parameter_variants=variants)
        segments=[]
        for s in replay["segments"]:
            if s["eligible"]:
                segments.append(dict(first_observed=s["audit"]["first_observed"],last_observed=s["audit"]["last_observed"],
                    parameters=s["parameter_candidates"],quotes=[_quote(e,plan["max_gap"]) for e in
                    _events(db,symbol,s["start_seq"],s["end_seq"]) if e["kind"] in ("book","quote")]))
        prefix=db.execute("SELECT MAX(seq) FROM events WHERE symbol=?",(symbol,)).fetchone()[0]
    return replay,segments,prefix


def run(path,symbol,tick,plan,*,start,end,progress=None):
    fold_plan(start,end,plan)
    replay,segments,prefix=load_segments(path,symbol,tick,plan)
    # Only the pinned, in-memory replay and quote paths are used below.
    folds=evaluate(segments,plan,start,end,progress) if replay["eligible"] else []
    return dict(schema_version=1,mode=MODE,symbol=symbol,tick=tick,start=start,end=end,plan=plan,
                audit=replay["audit"],through_seq=prefix,folds=folds,
                status="evaluated" if folds else "audit_blocked",
                summary=summarize(folds) if folds else None,execution_enabled=False,live_probability=None,
                live_trading_ready=False,completeness_verified=False)


def _validate_row(row,minimum,plan):
    span=row["span_fraction"];m=row["metrics"]
    if not finite(span) or not 0<=span<=1:
        raise ValueError("invalid span")
    if row["status"]=="insufficient_span":
        if m is not None:
            raise ValueError("invalid missing span")
        return
    if span<plan["min_span_fraction"] or not isinstance(m,dict) or set(m)!=set(metric_keys(plan)):
        raise ValueError("invalid metrics")
    if any(not count(m[k]) for k in ("total","complete","censored","targets","stops","timeouts")):
        raise ValueError("invalid outcomes")
    n=m["complete"]
    if (m["total"]!=n+m["censored"] or n!=m["targets"]+m["stops"]+m["timeouts"] or
        m["observed_target_rate"]!=(m["targets"]/n if n else None) or
        any(not finite(m[k]) if n else m[k] is not None for k in ("mean_net_points","mean_mfe","mean_mae")) or
        row["status"]!=status_for(m,minimum,plan)):
        raise ValueError("inconsistent metrics")
    if "completed_max_drawdown_points" in m:
        d=m["completed_max_drawdown_points"]
        if (not finite(d) or d<0) if n else d is not None:
            raise ValueError("invalid completed drawdown")
    if (any(not count(row[k]) for k in ("candidate_count","purged_boundary","skipped_overlap")) or
        row["candidate_count"]!=m["total"]+row["purged_boundary"]+row["skipped_overlap"]):
        raise ValueError("inconsistent opportunity counts")


def read_report(path,symbol):
    unavailable=dict(status="unavailable",execution_enabled=False)
    if path is None:
        return dict(unavailable,status="not_configured")
    path=Path(path)
    if not path.exists() and not path.is_symlink():
        return dict(unavailable,status="missing")
    try:
        r=read_object(path)
        flag_contract(r,MODE,symbol)
        if r["completeness_verified"] is not False:
            raise ValueError("invalid report flags")
        plan=r["plan"];policies=parse_plan(plan);planned=fold_plan(r["start"],r["end"],plan)
        settings=dict(start=r["start"],end=r["end"],tick=r["tick"],plan=plan)
        if r["status"]=="audit_blocked":
            if r["folds"] or r["summary"] is not None:
                raise ValueError("invalid blocked report")
            return dict(unavailable,status="blocked",settings=settings)
        if r["status"]!="evaluated" or len(r["folds"])!=len(planned):
            raise ValueError("fold count mismatch")
        for f,p in zip(r["folds"],planned):
            if any(f[k]!=v for k,v in p.items()) or set(f["development"])!=set(policies):
                raise ValueError("fold plan mismatch")
            for v in f["development"].values():
                _validate_row(v,plan["min_train_complete"],plan)
            if choose(f["development"],plan)!=f["selection"]:
                raise ValueError("selection mismatch")
            base,sel=f["holdout_baseline"],f["holdout_selected"]
            chosen=f["selection"]["selected"]
            _validate_row(base,plan["min_test_complete"],plan)
            if sel is not None:
                _validate_row(sel,plan["min_test_complete"],plan)
            if (chosen is None)!=(sel is None) or (chosen==BASELINE and sel!=base):
                raise ValueError("holdout choice mismatch")
            d=delta(sel,base)
            if d!=f["holdout_delta"] or f["deterioration_warning"] is not bool(chosen not in (None,BASELINE) and d is not None and d["mean_net_points"]<=0):
                raise ValueError("holdout delta mismatch")
        if summarize(r["folds"])!=r["summary"]:
            raise ValueError("summary mismatch")
        return dict(status="ready",settings=settings,summary=r["summary"],folds=r["folds"],execution_enabled=False)
    except (OSError,ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
        return unavailable


def main(*,regime_study=False):
    p=argparse.ArgumentParser(description="Offline regime-specific parameter optimization" if regime_study else __doc__)
    src=p.add_mutually_exclusive_group(required=True)
    src.add_argument("--db");src.add_argument("--config",help="Reviewed automation config")
    p.add_argument("--symbol",default="XAUTUSD");p.add_argument("--tick",type=float)
    p.add_argument("--plan",required=True);p.add_argument("--out")
    p.add_argument("--start",required=True,type=float);p.add_argument("--end",required=True,type=float)
    if regime_study:
        p.add_argument("--dimension",required=True,choices=("direction","volatility","combined"))
    a=p.parse_args()
    name="regime-optimization.json" if regime_study else "parameter-sensitivity.json"
    try:
        plan=json.loads(Path(a.plan).read_text())
        if a.config:
            from automation_config import load
            c=load(a.config);r=c["recording"];base=plan["baseline"]
            if a.tick is not None or a.symbol!="XAUTUSD":
                raise ValueError("config supplies tick and symbol")
            base_entry={k:v for k,v in base.items() if k not in RESEARCH_DEFAULTS}
            base_flow=research_settings({k:v for k,v in base.items() if k in RESEARCH_DEFAULTS})
            if (base_entry!=dict(target=r["target"],stop=r["stop"],min_delta_fraction=.2,min_depth_imbalance=0,
                           min_stack_count=1,max_event_age=300) or base_flow!=RESEARCH_DEFAULTS or plan["selection_cost_points"]!=r["cost_points"]):
                raise ValueError("plan baseline/selection cost must match recording configuration")
            path,symbol,tick=r["db"],c["symbol"],r["tick"]
            out=Path(a.out) if a.out else c["work_dir"]/name
        else:
            if a.tick is None or not a.out:
                raise ValueError("--db requires --tick and --out")
            path,symbol,tick,out=a.db,a.symbol,a.tick,Path(a.out)
        if out.exists() or out.is_symlink():
            raise ValueError("output already exists; choose a new report path")
        if not out.parent.is_dir():
            raise ValueError("report parent directory must exist")
        options=dict(start=a.start,end=a.end,progress=lambda m:print(m,file=sys.stderr,flush=True))
        if regime_study:
            from regime_optimization import run as regime_run
            report=regime_run(path,symbol,tick,plan,dimension=a.dimension,**options)
        else:
            report=run(path,symbol,tick,plan,**options)
        raw=json.dumps(report,indent=None if regime_study else 2,allow_nan=False)+"\n"
        # Publish fully written data without replacing a concurrently created report.
        with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=out.parent,prefix=".parameter-",delete=False) as f:
            temp=Path(f.name)
            try:
                f.write(raw)
            except BaseException:
                f.close();temp.unlink(missing_ok=True);raise
        try:
            os.link(temp,out)
        finally:
            temp.unlink(missing_ok=True)
        print(json.dumps(report["summary"]))
        raise SystemExit(0 if report["summary"] and report["summary"]["all_paired_evaluated"] else 1)
    except (OSError,ValueError,KeyError,TypeError,ArithmeticError,sqlite3.Error) as exc:
        p.error(str(exc))


if __name__=="__main__":
    main()
