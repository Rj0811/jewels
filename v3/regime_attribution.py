"""Causal regime context and descriptive outcome attribution, research only."""
from collections import Counter,defaultdict
import math

REGIMES=("bullish_trend","bearish_trend","balanced","transition","choppy","unknown")
VOLATILITIES=("normal","compression","expansion","unknown")


def unknown(as_of):
    return dict(regime="unknown",volatility="unknown",as_of_ts=as_of,bar_close_ts=None)


def capture(snapshot,as_of,bar_start):
    """Use the current causal classifier output and the latest closed 1m bar."""
    r=snapshot.get("regime")
    if not isinstance(r,dict) or r.get("regime") not in REGIMES[:-1] or r.get("volatility") not in VOLATILITIES[:-1]:
        return unknown(as_of)
    if not isinstance(bar_start,(int,float)) or not math.isfinite(bar_start) or bar_start%60:
        return unknown(as_of)
    close=bar_start+60
    if not 0<=as_of-close<60:
        return unknown(as_of)
    return dict(regime=r["regime"],volatility=r["volatility"],as_of_ts=as_of,bar_close_ts=close)


def validate(context,as_of):
    """Accept explicitly unknown data; reject forged, stale, or future known labels."""
    if context is None:
        return unknown(as_of)
    if not isinstance(context,dict) or context.get("as_of_ts")!=as_of or not math.isfinite(as_of):
        raise ValueError("regime context is not contemporaneous")
    r,v,close=context.get("regime"),context.get("volatility"),context.get("bar_close_ts")
    if r=="unknown" and v=="unknown" and close is None:
        return unknown(as_of)
    if (r not in REGIMES[:-1] or v not in VOLATILITIES[:-1]
            or not isinstance(close,(int,float)) or not math.isfinite(close)
            or close%60 or not 0<=as_of-close<60):
        raise ValueError("invalid or noncausal closed-bar regime context")
    return dict(regime=r,volatility=v,as_of_ts=as_of,bar_close_ts=close)


def labels(context):
    return context["regime"],context["volatility"]


def report(rows,opportunities,snapshots,*,describe,min_samples,tracked):
    """Regime-specific performance; pooled rows are holdout-only when requested."""
    def group(project,*,with_snapshots):
        bucket_rows=defaultdict(list)
        bucket_counts=defaultdict(Counter)
        bucket_snapshots=Counter()
        for r in rows:
            rg,vol=labels(r["regime_context"])
            bucket_rows[project(rg,vol,r["model"])].append(r)
        for (rg,vol,model,stage),n in opportunities.items():
            bucket_counts[project(rg,vol,model)][stage]+=n
        if with_snapshots:
            for (rg,vol),n in snapshots.items():
                bucket_snapshots[project(rg,vol,None)]+=n
        keys=set(bucket_rows)|set(bucket_counts)|set(bucket_snapshots)
        result={}
        for key in sorted(keys):
            counts=bucket_counts[key]
            metrics=describe(bucket_rows[key],min_samples)
            result[key]=dict(candidate_count=counts["candidate"],
                             purged_boundary=counts["purged_boundary"],
                             skipped_overlap=counts["skipped_overlap"],
                             observed_snapshot_count=bucket_snapshots[key] if with_snapshots and tracked else None,
                             censor_rate=metrics["censored"]/metrics["total"] if metrics["total"] else None,
                             **metrics)
        return result
    def nested(entries):
        out={}
        for (model,key),metrics in entries.items():
            out.setdefault(model,{})[key]=metrics
        return out
    by_regime=group(lambda r,v,m:r,with_snapshots=True)
    by_vol=group(lambda r,v,m:v,with_snapshots=True)
    by_joint=group(lambda r,v,m:f"{r}/{v}",with_snapshots=True)
    return dict(attribution="candidate_observation_time_closed_1m_context",
                snapshot_coverage_tracked=tracked,
                observed_snapshot_count=sum(snapshots.values()) if tracked else None,
                unknown_snapshot_count=sum(n for (r,v),n in snapshots.items() if r=="unknown") if tracked else None,
                candidate_count=sum(n for key,n in opportunities.items() if key[-1]=="candidate"),
                by_regime=by_regime,by_volatility=by_vol,by_regime_volatility=by_joint,
                by_model_regime=nested(group(lambda r,v,m:(m,r),with_snapshots=False)),
                by_model_volatility=nested(group(lambda r,v,m:(m,v),with_snapshots=False)),
                regimes_without_observations_or_candidates=[r for r in REGIMES if r not in by_regime],
                volatility_without_observations_or_candidates=[v for v in VOLATILITIES if v not in by_vol],
                execution_enabled=False,live_probability=None)
