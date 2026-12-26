"""Public historical OHLC only; never synthesize order flow."""
import json
import math
import re
import time
from urllib.parse import urlencode
from urllib.request import urlopen

URL="https://api.india.delta.exchange/v2/history/candles"

def validate_candles(rows, *, interval, start, end):
    if interval not in (60,300) or start%interval or end%interval or end<=start:
        raise ValueError("invalid candle window")
    bars={}
    for row in rows:
        ts=float(row["time"])
        if not math.isfinite(ts) or ts%interval:
            raise ValueError("unaligned candle")
        if not start<=ts<end:
            continue
        o,h,l,c=(float(row[k]) for k in ("open","high","low","close"))
        if not all(math.isfinite(v) and v>0 for v in (o,h,l,c)) or not l<=min(o,c)<=max(o,c)<=h:
            raise ValueError("invalid OHLC")
        bar=dict(ts=int(ts),open=o,high=h,low=l,close=c)
        if ts in bars and bars[ts]!=bar:
            raise ValueError("conflicting duplicate candle")
        bars[ts]=bar
    expected=list(range(start,end,interval))
    if sorted(bars)!=expected:
        raise ValueError("missing historical candles")
    return [bars[t] for t in expected]

def load_range(symbol, *, interval, start, end, timeout=15):
    if (not re.fullmatch(r"[A-Z0-9_]{1,40}",symbol) or interval not in (60,300)
            or not isinstance(start,int) or not isinstance(end,int)
            or start%interval or end%interval or not 0<end-start<=500*interval):
        raise ValueError("invalid history request")
    query=urlencode(dict(symbol=symbol,resolution={60:"1m",300:"5m"}[interval],start=start,end=end))
    with urlopen(URL+"?"+query,timeout=timeout) as response:
        data=json.load(response)
    if data.get("success") is not True or not isinstance(data.get("result"),list):
        raise ValueError("invalid history response")
    return validate_candles(data["result"],interval=interval,start=start,end=end)

def load(symbol, *, interval, count=100, now=None, timeout=15):
    if interval not in (60,300) or not isinstance(count,int) or not 1<=count<=500:
        raise ValueError("invalid history request")
    now=time.time() if now is None else now
    end=int(now//interval)*interval
    return load_range(symbol,interval=interval,start=end-count*interval,end=end,timeout=timeout)

def bootstrap(symbol, *, now=None):
    now=time.time() if now is None else now
    return {interval:load(symbol,interval=interval,now=now,timeout=3) for interval in (60,300)}
