"""Research flags for aggression without progress and delta disagreement."""
import math
from orderflow import features

def evidence(trades, now, tick_size, window=60, min_count=20,
             min_volume=20, delta_threshold=.6, max_progress_ticks=2):
    if not all(math.isfinite(x) and x>0 for x in (window,min_count,min_volume,max_progress_ticks)) or not 0<delta_threshold<=1:
        raise ValueError("invalid thresholds")
    trades=list(trades)
    current=features(trades,now,tick_size,window)
    previous=features([t for t in trades if t.ts<now-window],now-window,tick_size,window)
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
