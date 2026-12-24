"""Descriptive chronological holdout drift; not a live monitoring or trading gate."""
import argparse
import json
import math
from qualification import load_bundle, _counts
from pathlib import Path

def metrics(rows):
    n=c=x=t=0
    net=0.0
    for m in rows:
        if m is None:
            continue  # Model absent in an evaluated fold: zero attempts.
        a,b,d,e=_counts(m)
        n+=a;c+=b;x+=d;t+=e
        if b:
            value=m["completed_net_points"]
            if type(value) not in (int,float) or not math.isfinite(value):
                raise ValueError("invalid completed net points")
            net+=value
    return dict(attempts=n,completed=c,censored=x,targets=t,
                target_rate_lower=t/n if n else None,censor_rate=x/n if n else None,
                expectancy_points=net/c if c else None)

def diagnose(report,*,reference_folds,min_completed,max_target_drop,max_expectancy_drop,max_censor_increase):
    if type(reference_folds)!=int or reference_folds<1 or type(min_completed)!=int or min_completed<1:
        raise ValueError("invalid split or sample floor")
    limits=dict(target_rate_lower=max_target_drop,expectancy_points=max_expectancy_drop,censor_rate=max_censor_increase)
    if any(type(v) not in (int,float) or not math.isfinite(v) or v<0 for v in limits.values()) or max_target_drop>1 or max_censor_increase>1:
        raise ValueError("invalid drift thresholds")
    result=dict(status="insufficient",thresholds=limits,reference_folds=reference_folds,min_completed=min_completed,
                groups={},execution_enabled=False,live_probability=None)
    if report.get("eligible") is not True:
        return dict(result,reason="walk-forward ineligible")
    e=report["evaluation"]
    if e.get("mode")!="fixed_policy_walk_forward" or e.get("policy_fitted") is not False or e.get("pooled_development") is not False:
        raise ValueError("incompatible holdout evaluation")
    folds=e["folds"]
    if len(folds)!=e["planned_folds"] or sum(f["status"]=="evaluated" for f in folds)!=e["evaluated_folds"]:
        raise ValueError("fold count mismatch")
    if any(f["index"]!=i+1 or not f["holdout_start"]<f["holdout_end"] or (i and f["holdout_start"]<folds[i-1]["holdout_end"]) for i,f in enumerate(folds)):
        raise ValueError("unordered or overlapping holdouts")
    if reference_folds>=len(folds) or any(f["status"]!="evaluated" for f in folds):
        return dict(result,reason="split unavailable or planned fold not evaluated")
    if any(f["holdout"]["uncovered_span_seconds"]>1e-6 for f in folds):
        return dict(result,reason="incomplete holdout coverage")
    windows=[folds[:reference_folds],folds[reference_folds:]]
    result["windows"]=[dict(start=w[0]["holdout_start"],end=w[-1]["holdout_end"],folds=len(w)) for w in windows]
    names=sorted({name for f in folds for name in f["holdout"]["models"]})
    def compare(name=None):
        rows=[metrics([f["holdout"]["overall"] if name is None else f["holdout"]["models"].get(name) for f in w]) for w in windows]
        ref,recent=rows
        out=dict(reference=ref,monitoring=recent,status="insufficient",alerts=[],changes={})
        if min(ref["completed"],recent["completed"])<min_completed:
            return out
        changes={k:recent[k]-ref[k] for k in limits}
        alerts=[k for k,d in changes.items() if (d if k=="censor_rate" else -d)>limits[k]]
        return dict(out,changes=changes,alerts=alerts,status="alert" if alerts else "stable_within_thresholds")
    result["overall"]=compare()
    result["groups"]={name:compare(name) for name in names}
    statuses=[result["overall"]["status"]]+[v["status"] for v in result["groups"].values()]
    result["status"]="alert" if "alert" in statuses else "insufficient" if "insufficient" in statuses else "stable_within_thresholds"
    return result

def run(bundle,symbol,**settings):
    _,reports,digest=load_bundle(bundle,symbol)
    return dict(diagnose(reports["walk_forward"],**settings),symbol=symbol,
                mode="offline_holdout_drift",source_manifest_sha256=digest)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bundle",required=True)
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--reference-folds",type=int,required=True)
    p.add_argument("--min-completed",type=int,required=True)
    p.add_argument("--max-target-drop",type=float,required=True)
    p.add_argument("--max-expectancy-drop",type=float,required=True)
    p.add_argument("--max-censor-increase",type=float,required=True)
    p.add_argument("--out",help="Create new report (never overwrite)")
    args=vars(p.parse_args())
    out=args.pop("out")
    try:
        report=run(**args)
        raw=json.dumps(report,indent=2,allow_nan=False)
        if out:
            with Path(out).open("x",encoding="utf-8") as f:
                f.write(raw+"\n")
        print(raw)
    except (OSError,ValueError,KeyError,TypeError) as exc:
        p.error(str(exc))

if __name__=="__main__":
    main()
