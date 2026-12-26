"""Research flags for aggression without progress and delta disagreement."""
import math
from orderflow import features

RESEARCH_DEFAULTS=dict(evidence_window=60,evidence_min_count=20,evidence_min_volume=20,
    absorption_delta_threshold=.6,absorption_max_progress_ticks=2,footprint_bucket_ticks=1,
    footprint_imbalance_ratio=3,footprint_min_volume=5)

def research_settings(settings):
    """Bound offline feature variants; never a runtime configuration input."""
    p=dict(RESEARCH_DEFAULTS,**settings)
    if set(p)!=set(RESEARCH_DEFAULTS) or any(type(v) not in (int,float) or not math.isfinite(v) for v in p.values()):
        raise ValueError("invalid evidence research inputs")
    if (type(p["evidence_window"])!=int or not 30<=p["evidence_window"]<=180 or
        type(p["evidence_min_count"])!=int or not 1<=p["evidence_min_count"]<=1000 or
        not 0<p["evidence_min_volume"]<=1000000 or not 0<p["absorption_delta_threshold"]<=1 or
        not 0<p["absorption_max_progress_ticks"]<=100 or
        type(p["footprint_bucket_ticks"])!=int or not 1<=p["footprint_bucket_ticks"]<=100 or
        not 1<p["footprint_imbalance_ratio"]<=10 or not 0<p["footprint_min_volume"]<=1000000):
        raise ValueError("invalid evidence research bounds")
    return p

def research_evidence(trades,now,tick_size,settings):
    p=research_settings(settings)
    return evidence(trades,now,tick_size,window=p["evidence_window"],min_count=p["evidence_min_count"],
        min_volume=p["evidence_min_volume"],delta_threshold=p["absorption_delta_threshold"],
        max_progress_ticks=p["absorption_max_progress_ticks"],bucket_ticks=p["footprint_bucket_ticks"],
        imbalance_ratio=p["footprint_imbalance_ratio"],imbalance_min_volume=p["footprint_min_volume"])

def evidence(trades, now, tick_size, window=60, min_count=20,
             min_volume=20, delta_threshold=.6, max_progress_ticks=2, *, bucket_ticks=1,
             imbalance_ratio=3,imbalance_min_volume=5):
    if not all(math.isfinite(x) and x>0 for x in (window,min_count,min_volume,max_progress_ticks)) or not 0<delta_threshold<=1:
        raise ValueError("invalid thresholds")
    trades=list(trades)
    flow=dict(bucket_ticks=bucket_ticks,ratio=imbalance_ratio,min_volume=imbalance_min_volume)
    current=features(trades,now,tick_size,window,**flow)
    previous=features([t for t in trades if t.ts<now-window],now-window,tick_size,window,**flow)
    def ready(f):
        return f["count"]>=min_count and f["volume"]>=min_volume
    out={"ready":ready(current),"absorption_candidate":None,
         "exhaustion_candidate":None,"delta_disagreement":None,
         "current":current,"previous":previous,"decision":"WAIT"}
    if not out["ready"]:
        return out
    d=current["delta_fraction"]
    p=current["price_change"]
    recent=[t for t in trades if now-window<=t.ts<=now]
    span=max(t.price for t in recent)-min(t.price for t in recent)
    # Low range avoids confusing a large round trip with stationary price.
    if span<=max_progress_ticks*tick_size:
        if d>=delta_threshold:
            out["absorption_candidate"]="seller"
        elif d<=-delta_threshold:
            out["absorption_candidate"]="buyer"
    if ready(previous):
        old=previous["delta_fraction"]
        old_p=previous["price_change"]
        if old>=delta_threshold and old_p>0 and p>0 and d<old/2 and current["volume"]<previous["volume"]:
            out["exhaustion_candidate"]="buying"
        elif old<=-delta_threshold and old_p<0 and p<0 and d>old/2 and current["volume"]<previous["volume"]:
            out["exhaustion_candidate"]="selling"
        # Window-level disagreement, not swing-based CVD divergence.
        if p>=tick_size and current["delta"]<0:
            out["delta_disagreement"]="price_up_delta_down"
        elif p<=-tick_size and current["delta"]>0:
            out["delta_disagreement"]="price_down_delta_up"
    return out
