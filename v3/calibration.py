"""Offline development-only target-frequency calibration for a fixed policy.

Estimates are conditional on observable, completed quote paths. No probability
is exposed to the live pipeline, and sample gates do not imply proven skill.
"""
from collections import defaultdict
import math
from statistics import mean

COMPLETE={"target","stop","timeout"}
STATUSES=COMPLETE|{"censored"}


def check_settings(min_samples,max_censor_rate,min_folds=1):
    if (not isinstance(min_samples,int) or isinstance(min_samples,bool) or min_samples<1
            or not math.isfinite(max_censor_rate) or not 0<=max_censor_rate<1
            or not isinstance(min_folds,int) or isinstance(min_folds,bool) or min_folds<1):
        raise ValueError("invalid calibration settings")


def _rows(rows):
    """Validate label availability, identity and status before fitting/scoring."""
    result=list(rows)
    seen=set()
    for r in result:
        t,available=r["observed_ts"],r["label_available_ts"]
        key=(r["segment"],t,r["model"])
        if (not all(math.isfinite(v) for v in (t,available)) or not 0<t<=available
                or not isinstance(r["model"],str) or not r["model"]
                or r["status"] not in STATUSES or key in seen):
            raise ValueError("invalid or duplicate calibration label")
        seen.add(key)
        exit_ts=r["exit_ts"]
        if r["status"] in COMPLETE:
            if exit_ts is None or not math.isfinite(exit_ts) or not t<exit_ts<=available:
                raise ValueError("invalid completed label time")
        elif exit_ts is not None:
            raise ValueError("invalid censored label time")
    return result


def _wilson_iid(targets,n):
    """Descriptive 95% interval; assumes independent Bernoulli outcomes."""
    if not n:
        return None
    p=targets/n
    z=1.96
    center=(p+z*z/(2*n))/(1+z*z/n)
    half=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/(1+z*z/n)
    return [max(0,center-half),min(1,center+half)]


def _estimate(rows,min_samples,max_censor_rate):
    n=len(rows)
    complete=sum(r["status"] in COMPLETE for r in rows)
    targets=sum(r["status"]=="target" for r in rows)
    censored=n-complete
    censor_rate=censored/n if n else None
    enough=complete>=min_samples
    missing_ok=censor_rate is not None and censor_rate<=max_censor_rate
    eligible=enough and missing_ok
    return dict(attempted=n,complete=complete,targets=targets,censored=censored,
                censor_rate=censor_rate,minimum_complete_met=enough,censor_gate_met=missing_ok,
                eligible=eligible,
                # Laplace smoothing: uniform Beta(1,1) prior, fixed in advance.
                research_probability=(targets+1)/(complete+2) if eligible else None,
                observed_target_rate=targets/complete if complete else None,
                completed_target_rate_wilson_iid_only=_wilson_iid(targets,complete),
                all_attempts_target_rate_bounds=[targets/n,(targets+censored)/n] if n else None)


def fit(rows,*,cutoff,min_samples=100,max_censor_rate=.10):
    """Freeze per-model frequencies using only labels available BEFORE cutoff."""
    check_settings(min_samples,max_censor_rate)
    if not math.isfinite(cutoff) or cutoff<=0:
        raise ValueError("invalid calibration cutoff")
    rows=_rows(rows)
    if any(r["label_available_ts"]>=cutoff for r in rows):
        raise ValueError("development label not available before holdout")
    groups=defaultdict(list)
    for r in rows:
        groups[r["model"]].append(r)
    return dict(method="per_model_beta_1_1",cutoff=cutoff,min_samples=min_samples,
                max_censor_rate=max_censor_rate,
                models={m:_estimate(rs,min_samples,max_censor_rate) for m,rs in sorted(groups.items())},
                pooled_development_baseline=_estimate(rows,min_samples,max_censor_rate),
                live_probability=None)


def forecast(fitted,model):
    """Never use a holdout outcome or silently fall back to another model."""
    return fitted["models"].get(model,{}).get("research_probability")


def score(fitted,holdout_rows,*,fold,holdout_end):
    """Attach holdout labels to frozen scores, preserving censored attempts."""
    if not isinstance(fold,int) or fold<1 or not math.isfinite(holdout_end) or holdout_end<=fitted["cutoff"]:
        raise ValueError("invalid fold")
    rows=_rows(holdout_rows)
    if any(r["observed_ts"]<fitted["cutoff"] or r["label_available_ts"]>=holdout_end for r in rows):
        raise ValueError("holdout label outside frozen window")
    baseline=fitted["pooled_development_baseline"]["research_probability"]
    predictions=[forecast(fitted,r["model"]) for r in rows]
    return [dict(fold=fold,model=r["model"],segment=r["segment"],
                 observed_ts=r["observed_ts"],research_probability=p,
                 baseline_probability=baseline,
                 target_label=None if r["status"]=="censored" else int(r["status"]=="target"))
            for r,p in zip(rows,predictions)]


def _loss(rows,field):
    if not rows:
        return dict(brier_score=None,log_loss=None)
    return dict(
        brier_score=mean((r[field]-r["target_label"])**2 for r in rows),
        log_loss=mean(-math.log(r[field] if r["target_label"] else 1-r[field]) for r in rows))


def _metrics(records,min_samples,max_censor_rate,min_folds):
    n=len(records)
    predicted=[r for r in records if r["research_probability"] is not None]
    scored=[r for r in predicted if r["target_label"] is not None]
    censored=len(predicted)-len(scored)
    observed=sum(r["target_label"] for r in scored)
    paired=[r for r in scored if r["baseline_probability"] is not None]
    baseline=_loss(paired,"baseline_probability")
    paired_model=_loss(paired,"research_probability")
    b=baseline["brier_score"]
    skill=1-paired_model["brier_score"]/b if b is not None and b>0 else None
    bins=[]
    for i in range(10):
        group=[r for r in scored if min(9,int(10*r["research_probability"]))==i]
        p=mean(r["research_probability"] for r in group) if group else None
        y=mean(r["target_label"] for r in group) if group else None
        bins.append(dict(lower=i/10,upper=(i+1)/10,count=len(group),
                         mean_forecast=p,observed_target_rate=y))
    ece=(sum(b["count"]*abs(b["mean_forecast"]-b["observed_target_rate"])
             for b in bins if b["count"])/len(scored)) if scored else None
    folds=len({r["fold"] for r in scored})
    all_targets=sum(r["target_label"]==1 for r in records)
    all_censored=sum(r["target_label"] is None for r in records)
    censor_rate=censored/len(predicted) if predicted else None
    requirements=dict(minimum_scored_met=len(scored)>=min_samples,
                      minimum_folds_met=folds>=min_folds,
                      censor_gate_met=censor_rate is not None and censor_rate<=max_censor_rate)
    return dict(attempted=n,forecasted=len(predicted),abstained=n-len(predicted),
                censored_forecasts=censored,scored=len(scored),scored_folds=folds,
                forecast_coverage=len(predicted)/n if n else None,
                scoring_coverage=len(scored)/n if n else None,
                forecast_censor_rate=censor_rate,
                all_attempts_censored=all_censored,
                all_attempt_target_rate_bounds=[all_targets/n,(all_targets+all_censored)/n] if n else None,
                mean_forecast=mean(r["research_probability"] for r in scored) if scored else None,
                observed_target_rate=observed/len(scored) if scored else None,
                scored_target_rate_wilson_iid_only=_wilson_iid(observed,len(scored)),
                forecast_attempt_target_rate_bounds=[observed/len(predicted),(observed+censored)/len(predicted)] if predicted else None,
                expected_calibration_error=ece,reliability_bins=bins,
                **_loss(scored,"research_probability"),
                paired_baseline=dict(count=len(paired),model=paired_model,baseline=baseline,brier_skill=skill),
                evidence_requirements=requirements,minimum_evidence_met=all(requirements.values()))


def summarize(records,*,min_samples=100,max_censor_rate=.10,min_folds=3):
    """Pool disjoint holdouts only; metrics are descriptive, not live readiness."""
    check_settings(min_samples,max_censor_rate,min_folds)
    records=list(records)
    seen=set()
    groups=defaultdict(list)
    for r in records:
        key=(r["segment"],r["observed_ts"],r["model"])
        if key in seen:
            raise ValueError("duplicate out-of-sample forecast")
        seen.add(key)
        p,b=r["research_probability"],r["baseline_probability"]
        if any(v is not None and (not math.isfinite(v) or not 0<v<1) for v in (p,b)):
            raise ValueError("invalid forecast probability")
        if r["target_label"] not in (None,0,1):
            raise ValueError("invalid binary label")
        groups[r["model"]].append(r)
    return dict(overall=_metrics(records,min_samples,max_censor_rate,min_folds),
                models={m:_metrics(rs,min_samples,max_censor_rate,min_folds)
                        for m,rs in sorted(groups.items())},
                min_samples=min_samples,max_censor_rate=max_censor_rate,min_folds=min_folds,
                live_probability=None,execution_enabled=False)
