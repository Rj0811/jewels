"""Frozen development choice, validation, then untouched holdout."""
from collections import Counter
from historical_execution import POLICIES,BASELINE,simulate
from historical_reporting import report
from historical_strategy import MODELS

def evaluate(rows,signals,name,settings,end,*,model=None,stress=False):
    policy=POLICIES[name]
    costs=settings["stress_cost_points"] if stress else settings["cost_points"]
    trades=[];skips=Counter();examples=[];blocked_until=0;count=0
    for index,c in signals:
        if model is not None and c["model"]!=model:continue
        count+=1
        if c["trigger_ts"]<blocked_until:
            skips["overlap"]+=1
            if len(examples)<100:
                hypothetical=simulate(rows,index,c,policy,end=end,tick=settings["tick"],cost=costs,
                    fixed_stop=settings["fixed_stop_points"],horizon=settings["horizon_minutes"],selection_cost=settings["cost_points"])
                examples.append(dict(trigger_ts=c["trigger_ts"],model=c["model"],side=c["side"],reason="overlap",
                    counterfactual_reference=hypothetical))
            continue
        r=simulate(rows,index,c,policy,end=end,tick=settings["tick"],cost=costs,
                   fixed_stop=settings["fixed_stop_points"],horizon=settings["horizon_minutes"],selection_cost=settings["cost_points"])
        if r["status"]=="skipped":skips[r["reason"]]+=1;continue
        trades.append(r);blocked_until=r["exit_ts"]
    return report(trades,skips,count,examples)

def gate(metrics,settings):
    return (metrics["complete"]>=settings["min_complete"] and metrics["total"]>0 and
            metrics["censored"]/metrics["total"]<=.1 and metrics["mean_net_r"] is not None)

def paired_gate(normal,stress,settings):
    return gate(normal,settings) and gate(stress,settings)

def select(development,settings):
    """Use development outcomes only; never use holdout to rank alternatives."""
    base=development[BASELINE]
    if not paired_gate(base["metrics"],base["stress_metrics"],settings):
        return dict(selected=BASELINE,eligible=False,reason="insufficient_baseline_evidence")
    score=base["stress_metrics"]["mean_net_r"]
    choices=[]
    for name,r in development.items():
        if name==BASELINE or not paired_gate(r["metrics"],r["stress_metrics"],settings):continue
        if r["metrics"]["mean_net_r"]>base["metrics"]["mean_net_r"] and r["stress_metrics"]["mean_net_r"]>max(0,score):
            choices.append((r["stress_metrics"]["mean_net_r"],name))
    chosen=sorted(choices,key=lambda v:(-v[0],v[1]))[0][1] if choices else BASELINE
    values=development[chosen]
    eligible=values["metrics"]["mean_net_r"]>0 and values["stress_metrics"]["mean_net_r"]>0
    return dict(selected=chosen,eligible=eligible,reason="development_improvement" if choices else "baseline_retained")

def validate_frozen(results,selection,settings):
    base=results[BASELINE];chosen=results[selection["selected"]]
    if not selection["eligible"] or not all(paired_gate(x["metrics"],x["stress_metrics"],settings) for x in (base,chosen)):
        return dict(passes=False,reason="insufficient_evidence")
    net=chosen["metrics"]["mean_net_r"];stressed=chosen["stress_metrics"]["mean_net_r"]
    passes=net>0 and stressed>0
    if selection["selected"]!=BASELINE:
        passes=passes and net>base["metrics"]["mean_net_r"] and stressed>base["stress_metrics"]["mean_net_r"]
    return dict(passes=passes,reason="frozen_policy_passed" if passes else "frozen_policy_failed")
