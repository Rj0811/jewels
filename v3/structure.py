"""Causal closed-bar swing structure. Events are research evidence."""
import math
from statistics import median

def closed_suffix(bars, interval, now):
    """Discard pre-gap structure, not the valid history after the gap."""
    if interval<=0:
        raise ValueError("invalid interval")
    result=[]
    for b in bars:
        if b.ts+interval>now:
            continue
        if not all(math.isfinite(x) for x in (b.ts,b.open,b.high,b.low,b.close)) or not 0<b.low<=min(b.open,b.close)<=max(b.open,b.close)<=b.high:
            raise ValueError("invalid bar")
        if result and b.ts<=result[-1].ts:
            raise ValueError("unordered bar")
        if result and abs(b.ts-result[-1].ts-interval)>1e-6:
            result=[]
        result.append(b)
    return result

def structure(bars, now, interval=60, wing=2, displacement_ratio=1.5):
    if interval<=0 or wing<1 or displacement_ratio<=0:
        raise ValueError("invalid settings")
    closed=closed_suffix(bars,interval,now)
    out={"ready":False,"bias":"unknown","swings":[],"events":[]}
    if len(closed)<2*wing+2 or now-closed[-1].ts>=2*interval:
        return out
    out["ready"]=True
    active={}
    bias="unknown"
    for i,b in enumerate(closed):
        # Evaluate only levels confirmed before this bar.
        for side,s in list(active.items()):
            level=s["price"]
            broken=b.close>level if side=="high" else b.close<level
            swept=b.high>level and b.close<=level if side=="high" else b.low<level and b.close>=level
            direction="bullish" if side=="high" else "bearish"
            if broken:
                bodies=[abs(x.close-x.open) for x in closed[max(0,i-20):i]]
                base=median(bodies) if len(bodies)>=10 else 0
                body=b.close-b.open
                aligned=body>0 if side=="high" else body<0
                displacement=abs(body)>=displacement_ratio*base and aligned if base>0 else None
                kind="initial_break" if bias=="unknown" else "BOS" if bias==direction else "MSS_candidate"
                out["events"].append({"kind":kind,"direction":direction,"level":level,"ts":b.ts+interval,"displacement":displacement})
                bias=direction
                del active[side]
            elif swept and not s["swept"]:
                out["events"].append({"kind":"sweep_candidate","side":side,"level":level,"ts":b.ts+interval})
                s["swept"]=True
        j=i-wing
        if j<wing:
            continue
        pivot=closed[j]
        neighbors=closed[j-wing:j]+closed[j+1:j+wing+1]
        for side,valid,price in (("high",all(pivot.high>x.high for x in neighbors),pivot.high),("low",all(pivot.low<x.low for x in neighbors),pivot.low)):
            if valid:
                s={"side":side,"price":price,"pivot_ts":pivot.ts,"confirmed_ts":b.ts+interval}
                out["swings"].append(s)
                active[side]=dict(s,swept=False)
    out["bias"]=bias
    out["active_levels"]={k:v["price"] for k,v in active.items()}
    return out

def alignment(*results):
    if not results or any(not r["ready"] or r["bias"]=="unknown" for r in results):
        return "unknown"
    biases={r["bias"] for r in results}
    return next(iter(biases)) if len(biases)==1 else "mixed"
