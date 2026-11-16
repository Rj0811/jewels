#!/usr/bin/env python3
"""Research-only XAUUSD sweep scalp replay. No orders are placed.

Rules: 1H EMA regime is context/direction; 15m alignment is recorded but not
required. A completed 5m 10-bar liquidity sweep is followed by a 1m close
through the prior five-bar structure, displacement and 3-candle FVG. Enter on
the next 1m open after a close-confirmed FVG rejection. Fixed 5/10 point exits,
sweep-extreme stop, 240-bar time stop. Stop-first on ambiguous OHLC bars.
"""
from __future__ import annotations
import csv, json, math, statistics, bisect
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "data" / "xauusd" / "tickerlayer"
OUT = Path("reports/xauusd_sweep_scalp_backtest.json")
SPREAD_POINTS = 0.63
TIME_STOP = 240
TFSEC = {"1m":60,"5m":300,"15m":900,"1h":3600}

def load(tf):
    found={}
    for p in sorted((ROOT/tf).glob("*.csv")):
        with p.open(newline="",encoding="utf-8") as f:
            for r in csv.DictReader(f):
                ts=int(datetime.fromisoformat(r["timestamp"].replace("Z","+00:00")).timestamp())
                x={"time":ts,**{k:float(r[k]) for k in ("open","high","low","close")}}
                found[ts]=x
    return [found[t] for t in sorted(found)]

def ema(xs,n):
    if len(xs)<n: return None
    a=2/(n+1); v=xs[0]
    for x in xs[1:]: v=a*x+(1-a)*v
    return v

def bias_at(hourly, now):
    rows=[x for x in hourly if x["time"]+3600<=now]
    if len(rows)<55:return "neutral"
    c=[x["close"] for x in rows[-60:]]
    e20,e50=ema(c,20),ema(c,50)
    if c[-1]>e20>e50:return "bullish"
    if c[-1]<e20<e50:return "bearish"
    return "neutral"

def atr(rows,n=14):
    if len(rows)<n+1:return 0.0
    tr=[]
    for i in range(1,len(rows)):
        b,p=rows[i],rows[i-1]
        tr.append(max(b["high"]-b["low"],abs(b["high"]-p["close"]),abs(b["low"]-p["close"])))
    return sum(tr[-n:])/n

def fvg_trigger(m1, confirm, direction, times):
    left=bisect.bisect_left(times, confirm)
    right=bisect.bisect_right(times, confirm+15*60-60)
    for idx in range(max(left,20),right):
        b=m1[idx]
        hist=m1[max(0,idx-20):idx]; prev=m1[max(0,idx-5):idx]
        avg=sum(abs(x["close"]-x["open"]) for x in hist)/len(hist)
        body=abs(b["close"]-b["open"])
        if not avg or body<avg*1.15 or body<atr(m1[max(0,idx-15):idx+1])*0.4:continue
        if direction=="bearish":
            lo,hi=b["high"],m1[idx-2]["low"]
            valid=b["close"]<b["open"] and b["close"]<min(x["low"] for x in prev)
        else:
            lo,hi=m1[idx-2]["high"],b["low"]
            valid=b["close"]>b["open"] and b["close"]>max(x["high"] for x in prev)
        if valid and hi>lo and hi-lo>=0.03*atr(m1[max(0,idx-15):idx+1]):
            return {"time":b["time"],"low":lo,"high":hi,"mid":(lo+hi)/2}
    return None

