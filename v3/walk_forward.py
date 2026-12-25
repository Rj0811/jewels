"""Fixed-policy chronological walk-forward research, with no execution or fitting."""
import argparse
from bisect import bisect_left,bisect_right
from collections import Counter
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
from statistics import mean
from research_replay import replay_connection,_events
from statistics_engine import replay as outcome,summarize
import calibration
import regime_attribution as regimes


def _settings(start,end,train_seconds,test_seconds,horizon,max_gap,cost_points,min_samples):
    if not all(math.isfinite(x) for x in
               (start,end,train_seconds,test_seconds,horizon,max_gap,cost_points)):
        raise ValueError("nonfinite walk-forward setting")
    if start<=0 or end<=start or horizon<=0 or max_gap<=0 or cost_points<0:
        raise ValueError("invalid walk-forward setting")
    embargo=horizon+2*max_gap
    if min(train_seconds,test_seconds)<=embargo:
        raise ValueError("each window must exceed horizon plus two quote gaps")
    if not isinstance(min_samples,int) or min_samples<1:
        raise ValueError("invalid minimum samples")
    count=math.floor((end-start-train_seconds)/test_seconds)
    if not 1<=count<=1000:
        raise ValueError("request must contain 1..1000 complete test windows")
    return count,embargo


def _quote(event,max_gap):
    """Use observed quote time; a stale/invalid quote is a censoring barrier."""
    p=event["payload"]
    ts=event["observed_ts"]
    try:
        if not 0<=ts-event["exchange_ts"]<=max_gap:
            raise ValueError("stale quote")
        if event["kind"]=="quote":
            bid,ask=float(p["bid"]),float(p["ask"])
        else:
            bid=max(float(v["price"]) for v in p["buy"] if float(v["size"])>0)
            ask=min(float(v["price"]) for v in p["sell"] if float(v["size"])>0)
        if not all(math.isfinite(v) for v in (bid,ask)) or not 0<bid<=ask:
            raise ValueError("invalid quote")
    except (ValueError,KeyError,TypeError,OverflowError):
        bid=ask=0
    return dict(ts=ts,market_ts=event["exchange_ts"],bid=bid,ask=ask)


def _describe(rows,min_samples):
    summary=summarize(rows,min_samples)
    complete=[r for r in rows if r["status"]!="censored"]
    cumulative=peak=drawdown=0.0
    for r in complete:
        cumulative+=r["net_points"]
        peak=max(peak,cumulative)
        drawdown=max(drawdown,peak-cumulative)
    gains=sum(max(0,r["net_points"]) for r in complete)
    losses=sum(max(0,-r["net_points"]) for r in complete)
    summary.update(
        completed_net_points=cumulative if complete else None,
        completed_max_drawdown_points=drawdown if complete else None,
        profit_factor=gains/losses if losses else None,
        mean_mfe=mean(r["mfe"] for r in complete) if complete else None,
        mean_mae=mean(r["mae"] for r in complete) if complete else None,
        observed_positive_net_rate=sum(r["net_points"]>0 for r in complete)/len(complete) if complete else None)
    return summary


def _group(rows,min_samples):
    models={}
    for row in rows:
        models.setdefault(row["model"],[]).append(row)
    return dict(overall=_describe(rows,min_samples),
                models={name:_describe(rs,min_samples) for name,rs in sorted(models.items())})


def _span_seconds(segments,start,end):
    # Segment observation spans are not evidence of complete tick coverage.
    spans=sorted((max(start,s["first_observed"]),min(end,s["last_observed"]))
                 for s in segments)
    covered=0.0
    previous=start
    for a,b in spans:
        if b>max(a,previous):
            covered+=b-max(a,previous)
            previous=b
    return covered


def _evaluate_window(segments,start,end,*,horizon,max_gap,cost_points,embargo,min_samples,tracked):
    candidates=[]
    for index,s in enumerate(segments):
        times=s["candidate_times"]
        for c in s["candidates"][bisect_left(times,start):bisect_left(times,end)]:
            candidates.append((c["observed_ts"],index,c))
    # Stable chronological policy across models and segments.
    candidates.sort(key=lambda x:(x[0],x[1]))
    rows=[]
    counts=Counter()
    opportunities=Counter()
    observations=Counter()
    for s in segments:
        times=s["regime_times"]
        for context in s["regime_observations"][bisect_left(times,start):bisect_left(times,end)]:
            observations[regimes.labels(context)]+=1
    next_start=start
    for t,index,c in candidates:
        context=c["regime_context"]
        key=(*regimes.labels(context),c["model"])
        opportunities[(*key,"candidate")]+=1
        deadline=t+embargo
        if deadline>=end:
            counts["purged_boundary"]+=1
            opportunities[(*key,"purged_boundary")]+=1
            continue
        if t<next_start:
            counts["skipped_overlap"]+=1
            opportunities[(*key,"skipped_overlap")]+=1
            continue
        next_start=deadline
        segment=segments[index]
        qt=segment["quote_times"]
        quotes=segment["quotes"][bisect_right(qt,t):bisect_right(qt,deadline)]
        # A delayed pre-signal market quote is not an executable entry reference.
        quotes=(q if q.get("market_ts",q["ts"])>t else dict(q,bid=0,ask=0) for q in quotes)
        # No quotes are taken from another reset-delimited segment.
        r=outcome(c,quotes,horizon=horizon,cost_points=cost_points,max_gap=max_gap)
        r.update(observed_ts=t,segment=index,label_available_ts=deadline,regime_context=context)
        rows.append(r)
    span=_span_seconds(segments,start,end)
    summary=dict(start=start,end=end,observation_span_seconds=span,
                 uncovered_span_seconds=max(0,end-start-span),candidate_count=len(candidates),
                 purged_boundary=counts["purged_boundary"],skipped_overlap=counts["skipped_overlap"],
                 **_group(rows,min_samples))
    summary["regime_performance"]=regimes.report(rows,opportunities,observations,describe=_describe,min_samples=min_samples,tracked=tracked)
    return summary,rows,opportunities,observations


def _prepare_segments(segments):
    """Validate and index causal segments for repeated chronological windows."""
    segments=list(segments)
    prepared=[]
    tracked=bool(segments) and all("regime_observations" in s for s in segments)
    for s in segments:
        candidates=[dict(c,regime_context=regimes.validate(c.get("regime_context"),c["observed_ts"])) for c in s["candidates"]]
        quotes=list(s["quotes"])
        first,last=s["first_observed"],s["last_observed"]
        if not all(math.isfinite(v) for v in (first,last)) or first>last:
            raise ValueError("invalid segment span")
        ct=[c["observed_ts"] for c in candidates]
        keys=set()
        for c in candidates:
            key=(c["model"],c["side"],c["trigger_ts"])
            if (key in keys or not math.isfinite(c["trigger_ts"])
                    or c["trigger_ts"]>c["observed_ts"]):
                raise ValueError("duplicate or noncausal candidate")
            keys.add(key)
        qt=[q["ts"] for q in quotes]
        if (any(not math.isfinite(t) or not first<=t<=last for t in ct+qt)
                or ct!=sorted(ct) or qt!=sorted(qt)):
            raise ValueError("invalid segment event order")
        observations=[regimes.validate(c,c["as_of_ts"]) for c in s.get("regime_observations",[])]
        rt=[c["as_of_ts"] for c in observations]
        if rt!=sorted(rt) or any(not first<=t<=last for t in rt):
            raise ValueError("invalid regime observation order")
        prepared.append(dict(s,candidates=candidates,quotes=quotes,candidate_times=ct,quote_times=qt,
                             regime_observations=observations,regime_times=rt))
    prepared.sort(key=lambda s:s["first_observed"])
    if any(a["last_observed"]>b["first_observed"] for a,b in zip(prepared,prepared[1:])):
        raise ValueError("overlapping segments")
    return prepared,tracked


def evaluate_segments(segments,*,start,end,train_seconds,test_seconds,cost_points,
                      horizon=3600,max_gap=5,min_samples=100,calibrate=False,
                      calibration_max_censor_rate=.10,calibration_min_folds=3):
    """Evaluate a fixed policy. Inputs contain deduplicated candidates and quotes
    from causal replay; separate segments must never be joined for outcomes.
    """
    count,embargo=_settings(start,end,train_seconds,test_seconds,horizon,max_gap,cost_points,min_samples)
    if calibrate:
        calibration.check_settings(min_samples,calibration_max_censor_rate,calibration_min_folds)
    prepared,tracked=_prepare_segments(segments)
    folds=[]
    pooled=[]
    forecasts=[]
    pooled_opportunities=Counter()
    pooled_observations=Counter()
    first=min((s["first_observed"] for s in prepared),default=math.inf)
    last=max((s["last_observed"] for s in prepared),default=-math.inf)
    settings=dict(horizon=horizon,max_gap=max_gap,cost_points=cost_points,embargo=embargo,min_samples=min_samples,tracked=tracked)
    for i in range(count):
        train_start=start+i*test_seconds
        test_start=train_start+train_seconds
        test_end=test_start+test_seconds
        fold=dict(index=i+1,development_start=train_start,holdout_start=test_start,holdout_end=test_end)
        # Do not call a truncated recording a completed holdout window.
        if train_start<first or test_end>last:
            folds.append(dict(fold,status="insufficient_recorded_span"))
            continue
        if not _span_seconds(prepared,train_start,test_start) or not _span_seconds(prepared,test_start,test_end):
            folds.append(dict(fold,status="missing_segment_coverage"))
            continue
        development,dev_rows,_,_=_evaluate_window(prepared,train_start,test_start,**settings)
        if calibrate:
            fitted=calibration.fit(dev_rows,cutoff=test_start,min_samples=min_samples,
                                   max_censor_rate=calibration_max_censor_rate)
        holdout,rows,opportunities,observations=_evaluate_window(prepared,test_start,test_end,**settings)
        pooled.extend(rows)
        pooled_opportunities.update(opportunities)
        pooled_observations.update(observations)
        fold.update(status="evaluated",development=development,holdout=holdout)
        if calibrate:
            records=calibration.score(fitted,rows,fold=i+1,holdout_end=test_end)
            forecasts.extend(records)
            fold["calibration"]=dict(development_fit=fitted,holdout=calibration.summarize(
                records,min_samples=min_samples,max_censor_rate=calibration_max_censor_rate,min_folds=1))
        folds.append(fold)
    completed=sum(f["status"]=="evaluated" for f in folds)
    out=_group(pooled,min_samples)
    out["regime_performance"]=regimes.report(pooled,pooled_opportunities,pooled_observations,describe=_describe,min_samples=min_samples,tracked=tracked)
    result=dict(mode="fixed_policy_walk_forward",policy_fitted=False,
                candidate_policy="default pipeline; costs applied to outcome simulation",
                pooled_development=False,
                start=start,end=end,train_seconds=train_seconds,test_seconds=test_seconds,
                horizon=horizon,max_gap=max_gap,cost_points=cost_points,embargo_seconds=embargo,
                min_samples=min_samples,planned_folds=count,evaluated_folds=completed,
                unused_tail_seconds=max(0,end-(start+train_seconds+count*test_seconds)),
                folds=folds,out_of_sample=out,
                sample_minimum_met=bool(completed and out["overall"]["sample_minimum_met"]),
                completeness_verified=False,live_probability=None,execution_enabled=False)
    if calibrate:
        result["calibration"]=calibration.summarize(forecasts,min_samples=min_samples,
                     max_censor_rate=calibration_max_censor_rate,min_folds=calibration_min_folds)
        result["calibration"]["method"]="per_model_beta_1_1"
        result["calibration"]["estimand"]="target before stop or timeout, conditional on completed quote paths"
        result["calibration"]["research_only"]=True
    return result


def walk_forward(path,symbol,tick,*,start,end,train_seconds,test_seconds,cost_points,
                 horizon=3600,max_gap=5,min_samples=100,cadence=5,calibrate=False,
                 calibration_max_censor_rate=.10,calibration_min_folds=3):
    _settings(start,end,train_seconds,test_seconds,horizon,max_gap,cost_points,min_samples)
    if calibrate:
        calibration.check_settings(min_samples,calibration_max_censor_rate,calibration_min_folds)
    if not all(math.isfinite(v) and v>0 for v in (tick,cadence)):
        raise ValueError("invalid tick or cadence")
    uri=Path(path).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True)) as db:
        db.execute("BEGIN")
        research=replay_connection(db,symbol,tick,cadence=cadence,segments=True,regime_tracking=True)
        report=dict(symbol=symbol,eligible=False,audit=research["audit"],segments=[],
                    execution_enabled=False,live_probability=None,completeness_verified=False)
        segments=[]
        for s in research["segments"]:
            info={k:v for k,v in s.items() if k not in ("candidates","regime_observations")}
            report["segments"].append(info)
            if not s["eligible"]:
                continue
            quotes=[_quote(e,max_gap) for e in _events(db,symbol,s["start_seq"],s["end_seq"])
                    if e["kind"] in ("book","quote")]
            segments.append(dict(first_observed=s["audit"]["first_observed"],
                                 last_observed=s["audit"]["last_observed"],
                                 candidates=s["candidates"],quotes=quotes,regime_observations=s["regime_observations"]))
        if not research["eligible"]:
            return report
        evaluation=evaluate_segments(segments,start=start,end=end,train_seconds=train_seconds,
                                     test_seconds=test_seconds,cost_points=cost_points,
                                     horizon=horizon,max_gap=max_gap,min_samples=min_samples,
                                     calibrate=calibrate,calibration_max_censor_rate=calibration_max_censor_rate,
                                     calibration_min_folds=calibration_min_folds)
        report.update(eligible=evaluation["evaluated_folds"]>0,evaluation=evaluation)
        return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True)
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--tick",type=float,required=True)
    p.add_argument("--start",type=float,required=True,help="Fixed UTC epoch seconds")
    p.add_argument("--end",type=float,required=True,help="Fixed UTC epoch seconds")
    p.add_argument("--train-seconds",type=float,required=True)
    p.add_argument("--test-seconds",type=float,required=True)
    p.add_argument("--cost-points",type=float,required=True,help="Round-trip costs beyond spread")
    p.add_argument("--horizon",type=float,default=3600)
    p.add_argument("--max-gap",type=float,default=5)
    p.add_argument("--min-samples",type=int,default=100)
    p.add_argument("--cadence",type=float,default=5)
    p.add_argument("--calibrate",action="store_true",help="Fit development-only frequencies and score frozen holdout forecasts")
    p.add_argument("--calibration-max-censor-rate",type=float,default=.10)
    p.add_argument("--calibration-min-folds",type=int,default=3)
    a=p.parse_args()
    args=vars(a)
    path=args.pop("db")
    try:
        result=walk_forward(path,**args)
    except (ValueError,sqlite3.Error) as exc:
        p.error(str(exc))
    print(json.dumps(result,indent=2,allow_nan=False))
    raise SystemExit(0 if result["eligible"] else 1)


if __name__=="__main__":
    main()
