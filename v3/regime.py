"""Closed-bar regime classification; no directional trade instruction."""
from dataclasses import dataclass
import math
from statistics import median

@dataclass(frozen=True)
class Bar:
    ts: float
    open: float
    high: float
    low: float
    close: float

def classify(bars, now, interval=60, lookback=20, baseline=40):
    if interval<=0 or lookback<3 or baseline<lookback:
        raise ValueError("invalid configuration")
    out={"regime":"unknown","volatility":"unknown","efficiency":None,
         "atr":None,"volatility_ratio":None,"reason":"insufficient history"}
    closed=[b for b in bars if b.ts+interval<=now]
    for b in closed:
        if not all(math.isfinite(x) for x in (b.ts,b.open,b.high,b.low,b.close)) or not 0<b.low<=min(b.open,b.close)<=max(b.open,b.close)<=b.high:
            raise ValueError("invalid bar")
    n=baseline+lookback+1
    if len(closed)<n:
        return out
    w=closed[-n:]
    if any(abs(b.ts-a.ts-interval)>1e-6 for a,b in zip(w,w[1:])):
        return dict(out,reason="missing or unordered bars")
    if now-(w[-1].ts+interval)>=interval:
        return dict(out,reason="stale bars")
    tr=[max(b.high-b.low,abs(b.high-a.close),abs(b.low-a.close)) for a,b in zip(w,w[1:])]
    atr=sum(tr[-lookback:])/lookback
    base=median(tr[:-lookback])
    if base<=0:
        return dict(out,reason="zero baseline range")
    closes=[b.close for b in w[-lookback-1:]]
    net=closes[-1]-closes[0]
    path=sum(abs(b-a) for a,b in zip(closes,closes[1:]))
    efficiency=abs(net)/path if path else 0.0
    ratio=atr/base
    volatility="expansion" if ratio>=1.5 else "compression" if ratio<=.65 else "normal"
    if efficiency>=.55 and abs(net)>=2*atr and atr>0:
        regime="bullish_trend" if net>0 else "bearish_trend"
    elif efficiency<=.25:
        regime="balanced" if volatility!="expansion" else "choppy"
    else:
        regime="transition"
    return {"regime":regime,"volatility":volatility,"efficiency":efficiency,
            "atr":atr,"volatility_ratio":ratio,"reason":"closed bar classification"}
