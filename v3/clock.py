"""Clock integrity primitives; no inferred exchange clock correction."""
import math

FUTURE_TOLERANCE=0.25
MAX_AGE=30.0

def market_time(exchange_ts,receipt_ts,*,future_tolerance=FUTURE_TOLERANCE,max_age=MAX_AGE):
    """Preserve source time and derive a causal effective time for downstream use."""
    if not all(math.isfinite(v) for v in (exchange_ts,receipt_ts,future_tolerance,max_age)) or not 0<=future_tolerance<=1 or max_age<=0:
        raise ValueError("invalid clock parameters")
    age=receipt_ts-exchange_ts
    if age < -future_tolerance or age>max_age:
        raise ValueError(f"invalid market timestamp: age={age:.6f}s")
    return {"exchange_ts":exchange_ts,"receipt_ts":receipt_ts,
            "effective_ts":min(exchange_ts,receipt_ts),"signed_age":age,
            "future_within_tolerance":age<0}

class ClockMonitor:
    """Detect wall-clock jumps relative to monotonic elapsed time."""
    def __init__(self,max_jump=0.5):
        if not math.isfinite(max_jump) or max_jump<=0:
            raise ValueError("invalid clock jump threshold")
        self.max_jump=max_jump
        self.previous=None
    def observe(self,wall,monotonic):
        if not all(math.isfinite(v) for v in (wall,monotonic)):
            raise ValueError("invalid clock reading")
        if self.previous is not None:
            w,m=self.previous
            elapsed=monotonic-m
            drift=(wall-w)-elapsed
            if elapsed<0 or abs(drift)>self.max_jump:
                raise ValueError("local clock discontinuity")
        else:
            drift=0.0
        self.previous=(wall,monotonic)
        return drift
    def reset(self):
        self.previous=None
