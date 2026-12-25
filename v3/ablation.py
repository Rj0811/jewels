"""Read-only, fixed-policy baseline and one-condition ablation research."""
import argparse
from bisect import bisect_right
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
from research_policies import POLICIES,ABLATIONS,BASELINES
from research_replay import replay_connection,_events
from walk_forward import evaluate_segments,_settings,_quote


def _delta(a,b,field):
    x,y=a[field],b[field]
    return x-y if x is not None and y is not None else None


def _compare(variant,full):
    """Variant minus full, descriptive comparisons of independently chosen trades."""
    return dict(variant_complete=variant["complete"],full_complete=full["complete"],
                variant_censored=variant["censored"],full_censored=full["censored"],
                complete_count_difference=variant["complete"]-full["complete"],
                target_rate_difference=_delta(variant,full,"observed_target_rate"),
                mean_net_points_difference=_delta(variant,full,"mean_net_points"),
                completed_net_points_difference=_delta(variant,full,"completed_net_points"),
                completed_drawdown_difference=_delta(variant,full,"completed_max_drawdown_points"),
                both_sample_minimum_met=variant["sample_minimum_met"] and full["sample_minimum_met"])


def _signal_overlap(segments,variant,folds):
    """Compare candidate opportunities before boundary purge/overlap embargo."""
    windows=[(f["holdout_start"],f["holdout_end"]) for f in folds if f["status"]=="evaluated"]
    starts=[a for a,_ in windows]
    def in_holdout(t):
        i=bisect_right(starts,t)-1
        return i>=0 and t<windows[i][1]
    def keys(name):
        return {(i,c["observed_ts"],c["side"]) for i,s in enumerate(segments)
                for c in s["policies"][name] if in_holdout(c["observed_ts"])}
    full,other=keys("full"),keys(variant)
    return dict(full_observation_side_count=len(full),variant_observation_side_count=len(other),
                shared_observation_side_count=len(full&other),full_only=len(full-other),
                variant_only=len(other-full),pre_embargo=True)


def compare_segments(segments,*,selection_settings=None,**settings):
    """Every policy gets identical segment spans, quotes, and prespecified folds."""
    evaluations={}
    for name in POLICIES:
        prepared=[dict(first_observed=s["first_observed"],last_observed=s["last_observed"],
                       candidates=s["policies"][name],quotes=s["quotes"],
                       **({"regime_observations":s["regime_observations"]} if "regime_observations" in s else {})) for s in segments]
        evaluations[name]=evaluate_segments(prepared,**settings)
    full=evaluations["full"]
    policies={}
    for name,v in evaluations.items():
        entry=dict(description=POLICIES[name],kind="full" if name=="full" else "ablation" if name in ABLATIONS else "baseline",
                   evaluation=v)
        if name!="full":
            entry["versus_full"]=_compare(v["out_of_sample"]["overall"],full["out_of_sample"]["overall"])
            a=v["out_of_sample"]["regime_performance"]
            b=full["out_of_sample"]["regime_performance"]
            entry["regime_comparisons"]={}
            for dimension in ("by_regime","by_volatility","by_regime_volatility"):
                entry["regime_comparisons"][dimension]={
                    key:(_compare(a[dimension][key],b[dimension][key])
                         if key in a[dimension] and key in b[dimension] else None)
                    for key in sorted(set(a[dimension])|set(b[dimension]))}
            entry["holdout_signal_overlap"]=_signal_overlap(segments,name,full["folds"])
            entry["fold_comparisons"]=[
                dict(index=a["index"],**_compare(a["holdout"]["overall"],b["holdout"]["overall"]))
                for a,b in zip(v["folds"],full["folds"])
                if a["status"]==b["status"]=="evaluated"]
        policies[name]=entry
    result=dict(mode="fixed_policy_baselines_and_ablations",
                difference_definition="variant minus full; unpaired policy outcomes, descriptive only",
                common_settings=settings,policies=policies,
                evaluated_folds=full["evaluated_folds"],live_probability=None,
                completeness_verified=False,execution_enabled=False)
    if segments and all("rejection_observations" in s and "missed_candidates" in s for s in segments):
        from rejection_diagnostics import evaluate
        # evaluate_segments supplies these defaults when settings omit them.
        diagnostic_settings=dict(horizon=3600,max_gap=5,min_samples=100)
        diagnostic_settings.update(settings)
        result["rejection_diagnostics"]=evaluate(segments,full,diagnostic_settings,selection_settings=selection_settings)
    return result


def run(path,symbol,tick,*,start,end,train_seconds,test_seconds,cost_points,
        horizon=3600,max_gap=5,min_samples=100,cadence=5,
        selection_target=10.0,selection_stop=5.0,selection_cost_points=0.0,selection_max_spread=1.0):
    _settings(start,end,train_seconds,test_seconds,horizon,max_gap,cost_points,min_samples)
    if not all(math.isfinite(v) and v>0 for v in (tick,cadence)):
        raise ValueError("invalid tick or cadence")
    selection=dict(target=selection_target,stop=selection_stop,cost_points=selection_cost_points,max_spread=selection_max_spread)
    if not all(math.isfinite(v) for v in selection.values()) or min(selection_target,selection_stop,selection_max_spread)<=0 or selection_cost_points<0:
        raise ValueError("invalid candidate selection settings")
    # Keep existing default replay call semantics and legacy policy settings.
    overrides=selection if selection!=dict(target=10.0,stop=5.0,cost_points=0.0,max_spread=1.0) else None
    uri=Path(path).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True)) as db:
        db.execute("BEGIN")
        replay=replay_connection(db,symbol,tick,cadence=cadence,segments=True,comparisons=True,regime_tracking=True,rejection_tracking=True,strategy_settings=overrides)
        result=dict(symbol=symbol,eligible=False,audit=replay["audit"],segments=[],
                    live_probability=None,execution_enabled=False,completeness_verified=False)
        segments=[]
        for s in replay["segments"]:
            info={k:v for k,v in s.items() if k not in ("candidates","comparison_candidates","regime_observations","rejection_observations","missed_candidates")}
            result["segments"].append(info)
            if not s["eligible"]:
                continue
            policies=dict(full=s["candidates"],**s["comparison_candidates"])
            info["candidate_counts"]={k:len(v) for k,v in policies.items()}
            segments.append(dict(first_observed=s["audit"]["first_observed"],
                    last_observed=s["audit"]["last_observed"],policies=policies,
                    regime_observations=s["regime_observations"],
                    rejection_observations=s["rejection_observations"],missed_candidates=s["missed_candidates"],
                    quotes=[_quote(e,max_gap) for e in _events(db,symbol,s["start_seq"],s["end_seq"])
                            if e["kind"] in ("book","quote")]))
        if not replay["eligible"]:
            return result
        evaluation=compare_segments(segments,start=start,end=end,train_seconds=train_seconds,
                    test_seconds=test_seconds,cost_points=cost_points,horizon=horizon,
                    max_gap=max_gap,min_samples=min_samples,selection_settings=selection)
        result.update(eligible=evaluation["evaluated_folds"]>0,evaluation=evaluation,
                      tick_size=tick,cadence=cadence)
        return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True)
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--tick",type=float,required=True)
    p.add_argument("--start",type=float,required=True)
    p.add_argument("--end",type=float,required=True)
    p.add_argument("--train-seconds",type=float,required=True)
    p.add_argument("--test-seconds",type=float,required=True)
    p.add_argument("--cost-points",type=float,required=True)
    p.add_argument("--horizon",type=float,default=3600)
    p.add_argument("--max-gap",type=float,default=5)
    p.add_argument("--min-samples",type=int,default=100)
    p.add_argument("--cadence",type=float,default=5)
    p.add_argument("--selection-target",type=float,default=10)
    p.add_argument("--selection-stop",type=float,default=5)
    p.add_argument("--selection-cost-points",type=float,default=0)
    p.add_argument("--selection-max-spread",type=float,default=1)
    args=vars(p.parse_args())
    path=args.pop("db")
    try:
        result=run(path,**args)
    except (ValueError,sqlite3.Error) as exc:
        p.error(str(exc))
    print(json.dumps(result,indent=2,allow_nan=False))
    raise SystemExit(0 if result["eligible"] else 1)


if __name__=="__main__":
    main()
