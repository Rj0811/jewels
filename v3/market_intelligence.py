"""Causal, explanatory evidence only. Confluence is not probability."""
import math
from regime import Bar
from structure import structure
from event_calendar import event_risk

def aggregate(bars,interval,now):
    if interval not in (900,3600):
        raise ValueError("unsupported aggregation interval")
    groups={}
    for b in bars:
        if b.ts+300<=now:
            start=math.floor(b.ts/interval)*interval
            groups.setdefault(start,[]).append(b)
    out=[]
    for start,group in sorted(groups.items()):
        if start+interval<=now and [b.ts for b in group]==list(range(start,start+interval,300)):
            out.append(Bar(start,group[0].open,max(b.high for b in group),
                           min(b.low for b in group),group[-1].close))
    return out

def timeframe(bars,interval,now):
    closed=[b for b in bars if b.ts+interval<=now]
    suffix=[]
    for b in reversed(closed):
        if suffix and suffix[-1].ts-b.ts!=interval:
            break
        suffix.append(b)
    suffix.reverse()
    fresh=bool(suffix) and 0<=now-(suffix[-1].ts+interval)<interval
    result=structure(suffix,now,interval=interval) if fresh else {"ready":False,"bias":"unknown"}
    return dict(ready=result["ready"],bias=result["bias"],fresh=fresh,
                contiguous_bars=len(suffix),last_close_ts=suffix[-1].ts+interval if suffix else None)

def assess(snapshot,bars,now,calendar=None):
    frames={label:timeframe(bars[interval] if interval<900 else aggregate(bars[300],interval,now),interval,now)
            for label,interval in (("1m",60),("5m",300),("15m",900),("1h",3600))}
    direction={"BUY":"bullish","SELL":"bearish"}.get((snapshot.get("candidate") or {}).get("side"))
    votes={k:v["bias"] for k,v in frames.items() if v["ready"] and v["bias"] in ("bullish","bearish")}
    missing=[k for k in frames if k not in votes]
    conflicts=[]
    if len(set(votes.values()))>1:
        conflicts.append("timeframe directions disagree")
    support=[k for k,v in votes.items() if v==direction] if direction else []
    oppose=[k for k,v in votes.items() if v!=direction] if direction else []
    if oppose:
        conflicts.append("candidate opposed by "+", ".join(oppose))
    market=snapshot.get("market",{})
    regime=snapshot.get("regime",{}).get("regime")
    if direction:
        sign=1 if direction=="bullish" else -1
        if regime in ("bullish_trend","bearish_trend") and regime!=direction+"_trend":
            conflicts.append("regime opposes candidate")
        delta=market.get("delta_60s")
        if market.get("quote_fresh") and snapshot.get("readiness",{}).get("trade_coverage") and type(delta) in (int,float) and math.isfinite(delta) and delta*sign<0:
            conflicts.append("signed delta opposes candidate")
        liquidity=snapshot.get("liquidity",{})
        imbalance=liquidity.get("imbalance")
        if liquidity.get("fresh") and type(imbalance) in (int,float) and math.isfinite(imbalance) and imbalance*sign<0:
            conflicts.append("fresh depth imbalance opposes candidate")
    risk=event_risk(calendar,now)
    return dict(timeframes=frames,confluence=dict(candidate_direction=direction,support=support,
                opposition=oppose,unknown=missing,score=len(support)/len(frames) if direction else None,
                score_kind="fraction_of_four_timeframes_supporting_candidate_not_probability"),
                conflicts=conflicts,missing_evidence=missing,event_risk=risk,execution_enabled=False)
