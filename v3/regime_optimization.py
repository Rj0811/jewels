"""Offline walk-forward regime-routed parameter optimization; never a live policy."""
from bisect import bisect_left
import math
from pathlib import Path

from parameter_sensitivity import (BASELINE, parse_plan, fold_plan, prepare_policies,
    load_segments, assess, choose, delta, _validate_row)
from production_status import read_object, flag_contract, finite
from regime_attribution import REGIMES, VOLATILITIES

MODE="offline_regime_parameter_optimization"
UNKNOWN="unknown"


def groups(dimension):
    if dimension=="direction":
        return (*REGIMES[:-1],UNKNOWN)
    if dimension=="volatility":
        return (*VOLATILITIES[:-1],UNKNOWN)
    if dimension=="combined":
        return (*(f"{r}/{v}" for r in REGIMES[:-1] for v in VOLATILITIES[:-1]),UNKNOWN)
    raise ValueError("invalid regime dimension")


def group(candidate,dimension):
    r,v=(candidate["regime_context"][k] for k in ("regime","volatility"))
    if UNKNOWN in (r,v):
        return UNKNOWN
    return r if dimension=="direction" else v if dimension=="volatility" else f"{r}/{v}"


def window(segment,start,end):
    times=segment["candidate_times"]
    return segment["candidates"][bisect_left(times,start):bisect_left(times,end)]


def with_candidates(segment,candidates):
    return dict(segment,candidates=candidates,candidate_times=[c["observed_ts"] for c in candidates])


def selection(development,plan,label):
    if label==UNKNOWN:
        return dict(selected=BASELINE,reason="unknown_regime",scores={},near_best=[])
    if development is None:
        return dict(selected=BASELINE,reason="no_development_candidates",scores={},near_best=[])
    choice=choose(development,plan)
    return dict(choice,selected=choice["selected"] or BASELINE)


def route(prepared,mapping,start,end,dimension):
    """One chronological stream per segment, followed by one global embargo."""
    routed=[]
    for i,base in enumerate(prepared[BASELINE]):
        accepted=[]
        for name,segments in prepared.items():
            accepted.extend(c for c in window(segments[i],start,end)
                            if mapping[group(c,dimension)]["selected"]==name)
        accepted.sort(key=lambda c:c["observed_ts"])
        seen=set()
        unique=[]
        for c in accepted:
            key=(c["model"],c["side"],c["trigger_ts"])
            if key not in seen:
                seen.add(key);unique.append(c)
        routed.append(with_candidates(base,unique))
    return routed


def summarize(folds):
    pairs=[f for f in folds if f["holdout_delta"] is not None]
    return dict(planned_folds=len(folds),paired_folds=len(pairs),all_paired_evaluated=bool(folds) and len(pairs)==len(folds),
                variant_mapping_folds=sum(any(v["selected"]!=BASELINE for v in f["selection_map"].values()) for f in folds),
                variant_group_selections=sum(v["selected"]!=BASELINE for f in folds for v in f["selection_map"].values()),
                deterioration_warnings=sum(f["deterioration_warning"] for f in folds),
                mean_fold_holdout_delta_points=(math.fsum(f["holdout_delta"]["mean_net_points"] for f in pairs)/len(pairs)
                                                if pairs and len(pairs)==len(folds) else None))


def evaluate(segments,plan,start,end,dimension,progress=None):
    labels=groups(dimension)
    policies=parse_plan(plan)
    folds=fold_plan(start,end,plan)
    prepared=prepare_policies(segments,policies)
    notify=progress or (lambda m:None)
    results=[]
    for f in folds:
        a,b,c=f["development_start"],f["holdout_start"],f["holdout_end"]
        notify(f"Fold {f['index']} regime development")
        buckets={}
        for name,stream in prepared.items():
            per_group={}
            for i,s in enumerate(stream):
                for candidate in window(s,a,b):
                    label=group(candidate,dimension)
                    if label!=UNKNOWN:
                        per_group.setdefault(label,{}).setdefault(i,[]).append(candidate)
            buckets[name]=per_group
        dev={}
        mapping={}
        for label in labels:
            if label!=UNKNOWN and any(label in x for x in buckets.values()):
                dev[label]={name:assess([with_candidates(s,buckets[name].get(label,{}).get(i,[]))
                                        for i,s in enumerate(stream)],a,b,plan["min_train_complete"],plan)
                            for name,stream in prepared.items()}
            mapping[label]=selection(dev.get(label),plan,label)
        notify(f"Fold {f['index']} frozen routed holdout")
        baseline=assess(prepared[BASELINE],b,c,plan["min_test_complete"],plan)
        changed=any(v["selected"]!=BASELINE for v in mapping.values())
        routed=assess(route(prepared,mapping,b,c,dimension),b,c,plan["min_test_complete"],plan) if changed else baseline
        d=delta(routed,baseline)
        results.append(dict(f,development=dev,selection_map=mapping,holdout_baseline=baseline,
                            holdout_routed=routed,holdout_delta=d,
                            deterioration_warning=bool(changed and d is not None and d["mean_net_points"]<=0)))
    return results


def run(path,symbol,tick,plan,*,start,end,dimension,progress=None):
    groups(dimension);fold_plan(start,end,plan)
    replay,segments,prefix=load_segments(path,symbol,tick,plan)
    folds=evaluate(segments,plan,start,end,dimension,progress) if replay["eligible"] else []
    return dict(schema_version=1,mode=MODE,symbol=symbol,tick=tick,start=start,end=end,plan=plan,
                dimension=dimension,audit=replay["audit"],through_seq=prefix,folds=folds,
                status="evaluated" if folds else "audit_blocked",summary=summarize(folds) if folds else None,
                execution_enabled=False,live_probability=None,live_trading_ready=False,completeness_verified=False)


def read_report(path,symbol):
    unavailable=dict(status="unavailable",execution_enabled=False)
    if path is None:
        return dict(unavailable,status="not_configured")
    path=Path(path)
    if not path.exists() and not path.is_symlink():
        return dict(unavailable,status="missing")
    try:
        # Bounded even for the maximum 15 known groups x 13 policies x 24 folds.
        r=read_object(path,max_bytes=8*1024*1024)
        flag_contract(r,MODE,symbol)
        if r["completeness_verified"] is not False or not finite(r["tick"]) or r["tick"]<=0:
            raise ValueError("invalid report flags/settings")
        plan=r["plan"];policies=parse_plan(plan);planned=fold_plan(r["start"],r["end"],plan)
        labels=groups(r["dimension"])
        settings=dict(start=r["start"],end=r["end"],tick=r["tick"],plan=plan,dimension=r["dimension"])
        if r["status"]=="audit_blocked":
            if r["folds"] or r["summary"] is not None:
                raise ValueError("invalid blocked report")
            return dict(unavailable,status="blocked",settings=settings)
        if r["status"]!="evaluated" or len(r["folds"])!=len(planned):
            raise ValueError("fold count mismatch")
        for f,p in zip(r["folds"],planned):
            if any(f[k]!=v for k,v in p.items()) or not set(f["development"])<=set(labels)-{UNKNOWN}:
                raise ValueError("fold plan mismatch")
            for dev in f["development"].values():
                if set(dev)!=set(policies):
                    raise ValueError("development policy mismatch")
                for v in dev.values():
                    _validate_row(v,plan["min_train_complete"],plan)
            mapping={k:selection(f["development"].get(k),plan,k) for k in labels}
            if mapping!=f["selection_map"]:
                raise ValueError("selection mismatch")
            base,routed=f["holdout_baseline"],f["holdout_routed"]
            for row in (base,routed):
                _validate_row(row,plan["min_test_complete"],plan)
            changed=any(v["selected"]!=BASELINE for v in mapping.values())
            d=delta(routed,base)
            if (not changed and routed!=base) or d!=f["holdout_delta"] or f["deterioration_warning"] is not bool(changed and d is not None and d["mean_net_points"]<=0):
                raise ValueError("holdout mismatch")
        if summarize(r["folds"])!=r["summary"]:
            raise ValueError("summary mismatch")
        return dict(status="ready",settings=settings,summary=r["summary"],folds=r["folds"],execution_enabled=False)
    except (OSError,ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
        return unavailable


if __name__=="__main__":
    from parameter_sensitivity import main
    main(regime_study=True)
