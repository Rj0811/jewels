"""Alert-only XAUUSD ICT event scanner. Uses completed OHLCV candles; never places orders."""
from __future__ import annotations
from typing import Any, Dict, List, Optional
import math

def _valid(c: Dict[str, Any]) -> bool:
    try:
        o,h,l,cl = (float(c[k]) for k in ("open","high","low","close"))
        return all(math.isfinite(x) for x in (o,h,l,cl)) and h >= max(o,cl) and l <= min(o,cl) and h >= l
    except (KeyError, TypeError, ValueError):
        return False

def _sweeps(bars: List[Dict[str, Any]], lookback: int = 20, scan: int = 30) -> List[Dict[str, Any]]:
    found=[]
    start=max(lookback, len(bars)-scan)
    for i in range(start, len(bars)):
        prior=bars[i-lookback:i]; b=bars[i]
        if not all(_valid(x) for x in prior+[b]): continue
        bsl=max(float(x["high"]) for x in prior)
        ssl=min(float(x["low"]) for x in prior)
        hi,lo,cl=float(b["high"]),float(b["low"]),float(b["close"])
        if hi>bsl and cl<bsl:
            found.append({"kind":"BUY_SIDE_LIQUIDITY_SWEEP","direction":"bearish","level":bsl,
                          "extreme":hi,"close":cl,"time":int(b.get("time",0)),"index":i,"timeframe":"1m"})
        if lo<ssl and cl>ssl:
            found.append({"kind":"SELL_SIDE_LIQUIDITY_SWEEP","direction":"bullish","level":ssl,
                          "extreme":lo,"close":cl,"time":int(b.get("time",0)),"index":i,"timeframe":"1m"})
    return found

def _displacement(bars, i, direction):
    if i < 14 or not _valid(bars[i]): return False
    ranges=[float(x["high"])-float(x["low"]) for x in bars[i-14:i] if _valid(x)]
    if not ranges: return False
    b=bars[i]; body=abs(float(b["close"])-float(b["open"]))
    aligned=float(b["close"])>float(b["open"]) if direction=="bullish" else float(b["close"])<float(b["open"])
    return aligned and body >= (sum(ranges)/len(ranges))*1.2

def _mss_after_sweep(bars, sweep_i, direction):
    for i in range(sweep_i+1, len(bars)):
        if i < 10 or not _valid(bars[i]): continue
        prior=bars[max(sweep_i+1,i-10):i]
        if not prior: continue
        if direction=="bullish" and float(bars[i]["close"])>max(float(x["high"]) for x in prior) and _displacement(bars,i,direction):
            return i
        if direction=="bearish" and float(bars[i]["close"])<min(float(x["low"]) for x in prior) and _displacement(bars,i,direction):
            return i
    return None

def _fvg_retest(bars, mss_i, direction):
    # Three-candle imbalance formed after the shift, then a later completed candle taps
    # the zone and closes back away from it. A wick touch alone is not rejection.
    for i in range(max(mss_i+1,2), len(bars)-1):
        if not all(_valid(x) for x in bars[i-2:i+1]): continue
        if direction=="bullish":
            lo=float(bars[i-2]["high"]); hi=float(bars[i]["low"])
            if hi<=lo: continue
        else:
            lo=float(bars[i]["high"]); hi=float(bars[i-2]["low"])
            if hi<=lo: continue
        for j in range(i+1,len(bars)):
            b=bars[j]
            if not _valid(b): continue
            touched=float(b["low"])<=hi and float(b["high"])>=lo
            rejected=float(b["close"])>hi if direction=="bullish" else float(b["close"])<lo
            if touched and rejected:
                return {"low":lo,"high":hi,"formed_time":int(bars[i].get("time",0)),
                        "retest_time":int(b.get("time",0)),"retest_index":j}
    return None

def analyze_market_events(candles_by_tf: Dict[str,List[Dict[str,Any]]], symbol="XAUTUSD"):
    one=candles_by_tf.get("1m") or []
    five=candles_by_tf.get("5m") or []
    fifteen=candles_by_tf.get("15m") or []
    hourly=candles_by_tf.get("1h") or []
    if len(one)<22: return {"status":"insufficient_data","symbol":symbol,"events":[],"verification":None}
    sweeps=_sweeps(one)
    events=[]
    verification=None
    if sweeps:
        sw=sweeps[-1]; direction=sw["direction"]
        events.append({k:v for k,v in sw.items() if k!="index"})
        mss_i=_mss_after_sweep(one,sw["index"],direction)
        fvg=_fvg_retest(one,mss_i,direction) if mss_i is not None else None
        five_bias="neutral"
        if len(five)>=12 and all(_valid(x) for x in five[-12:]):
            if float(five[-1]["close"])>float(five[-12]["close"]): five_bias="bullish"
            elif float(five[-1]["close"])<float(five[-12]["close"]): five_bias="bearish"
        h1_bias="neutral"
        if len(hourly)>=12 and all(_valid(x) for x in hourly[-12:]):
            if float(hourly[-1]["close"])>float(hourly[-12]["close"]): h1_bias="bullish"
            elif float(hourly[-1]["close"])<float(hourly[-12]["close"]): h1_bias="bearish"
        events.append({"kind":"LIQUIDITY_EVENT","direction":direction,"level":sw["level"],
                       "time":sw["time"],"five_minute_context":five_bias,"hourly_context":h1_bias})
        missing=[]
        if mss_i is None: missing.append("post-sweep 1m displacement and structure shift")
        if fvg is None: missing.append("post-shift FVG retest and rejection")
        verification={
            "status":"SETUP_FORMING" if mss_i is not None else "WAIT_FOR_CONFIRMATION",
            "direction":direction,"sweep_level":sw["level"],"sweep_extreme":sw["extreme"],
            "structure_shift_confirmed":mss_i is not None,
            "structure_shift_time":int(one[mss_i].get("time",0)) if mss_i is not None else None,
            "fvg_retest_rejection_confirmed":fvg is not None,"entry_zone":fvg,
            "stop_reference":sw["extreme"],"five_minute_context":five_bias,
            "fifteen_minute_bars_available":len(fifteen),"hourly_context":h1_bias,
            "entry_confirmed":False,"missing":missing,
            "instruction":"WAIT. This is an alert for manual review, not an entry instruction. Confirm spread, execution costs, stop distance and next liquidity target yourself."
        }
        if fvg:
            verification["status"]="RETEST_CONFIRMED_REVIEW_REQUIRED"
    return {"status":"ok","symbol":symbol,"events":events,"verification":verification}

def format_telegram_alert(result):
    symbol=result.get("symbol","XAUTUSD"); messages=[]
    for event in result.get("events",[]):
        title="BUY-SIDE LIQUIDITY SWEPT" if event["kind"]=="BUY_SIDE_LIQUIDITY_SWEEP" else "SELL-SIDE LIQUIDITY SWEPT"
        messages.append({"type":"event","text":f"JEWELS | {symbol}\n{title}\nBias: {event['direction']}\nLevel: {event['level']:.2f}\nUTC: {event['time']}\nAlert only — no order placed."})
    v=result.get("verification")
    if v:
        zone=v.get("entry_zone")
        zone_text=f"{zone['low']:.2f}–{zone['high']:.2f}" if zone else "not established"
        messages.append({"type":"verification","text":
            f"JEWELS | {symbol} TRADE VERIFICATION\nStatus: {v['status']}\nDirection: {v['direction']}\n"
            f"Sweep: {v['sweep_level']:.2f} | stop reference: {v['stop_reference']:.2f}\n"
            f"1m displacement + structure: {'yes' if v['structure_shift_confirmed'] else 'no'}\n"
            f"FVG retest/rejection: {'yes' if v['fvg_retest_rejection_confirmed'] else 'no'}\n"
            f"FVG zone: {zone_text}\n5m: {v['five_minute_context']} | 1h: {v['hourly_context']}\n"
            f"Missing: {', '.join(v['missing']) or 'none'}\nWAIT — entry is not confirmed; manual risk/cost check required."})
    return messages
