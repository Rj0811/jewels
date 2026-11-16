"""PAXGUSD-only, close-confirmed 15m/5m/1m scalp setup analysis.

This module reports analytical setup states only. It never places orders.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
import math
import time

TIMEFRAMES = {"1m": 60, "5m": 300, "15m": 900}


def _closed_candles(candles: List[Dict[str, Any]], timeframe: str, now: int) -> List[Dict[str, float]]:
    seconds = TIMEFRAMES[timeframe]
    result = []
    for candle in candles or []:
        try:
            stamp = int(float(candle.get("time", 0)))
            values = {key: float(candle[key]) for key in ("open", "high", "low", "close")}
            if stamp <= 0 or stamp + seconds > now:
                continue
            if not all(math.isfinite(value) for value in values.values()):
                continue
            if values["high"] < max(values["open"], values["close"], values["low"]):
                continue
            if values["low"] > min(values["open"], values["close"], values["high"]):
                continue
            result.append({"time": stamp, **values})
        except (TypeError, ValueError, KeyError, OverflowError):
            continue
    result.sort(key=lambda item: item["time"])
    deduped = {}
    for candle in result:
        deduped[candle["time"]] = candle
    return list(deduped.values())


def _market_bias(candles: List[Dict[str, float]]) -> str:
    if len(candles) < 20:
        return "neutral"
    closes = [c["close"] for c in candles]
    ema = closes[0]
    alpha = 2.0 / 21.0
    for close in closes[1:]:
        ema = alpha * close + (1.0 - alpha) * ema
    recent_high = max(c["high"] for c in candles[-6:-1])
    recent_low = min(c["low"] for c in candles[-6:-1])
    last = candles[-1]
    if last["close"] > ema and last["close"] > recent_high:
        return "bullish"
    if last["close"] < ema and last["close"] < recent_low:
        return "bearish"
    return "neutral"


def _find_liquidity_sweep(candles: List[Dict[str, float]], direction: str, lookback: int = 20) -> Optional[Dict[str, float]]:
    if len(candles) < lookback + 1:
        return None
    # Most recent valid sweep is used; levels are computed only from bars before the sweep.
    for index in range(len(candles) - 1, lookback - 1, -1):
        prior = candles[index - lookback:index]
        bar = candles[index]
        if direction == "bullish":
            level = min(c["low"] for c in prior)
            if bar["low"] < level and bar["close"] > level:
                return {"time": bar["time"], "level": level, "extreme": bar["low"], "close": bar["close"]}
        else:
            level = max(c["high"] for c in prior)
            if bar["high"] > level and bar["close"] < level:
                return {"time": bar["time"], "level": level, "extreme": bar["high"], "close": bar["close"]}
    return None


def _find_displacement_fvg(candles: List[Dict[str, float]], direction: str, after_time: int) -> Optional[Dict[str, float]]:
    eligible = [c for c in candles if c["time"] > after_time]
    if len(eligible) < 4:
        return None
    all_candles = candles
    first_index = max(2, len(all_candles) - 14)
    for index in range(len(all_candles) - 1, first_index - 1, -1):
        bar = all_candles[index]
        if bar["time"] <= after_time:
            break
        history = all_candles[max(0, index - 20):index]
        if len(history) < 5:
            continue
        avg_body = sum(abs(c["close"] - c["open"]) for c in history) / len(history)
        body = abs(bar["close"] - bar["open"])
        if avg_body <= 0 or body < avg_body * 1.5:
            continue
        prior = all_candles[max(0, index - 5):index]
        if len(prior) < 5:
            continue
        if direction == "bullish":
            gap_low, gap_high = all_candles[index - 2]["high"], bar["low"]
            structure_break = bar["close"] > max(c["high"] for c in prior)
            displacement = bar["close"] > bar["open"]
        else:
            gap_low, gap_high = bar["high"], all_candles[index - 2]["low"]
            structure_break = bar["close"] < min(c["low"] for c in prior)
            displacement = bar["close"] < bar["open"]
        if displacement and structure_break and gap_high > gap_low:
            return {
                "time": bar["time"],
                "low": float(gap_low),
                "high": float(gap_high),
                "mid": float((gap_low + gap_high) / 2.0),
                "displacementClose": float(bar["close"]),
            }
    return None


def analyze_paxg_scalp(candles_by_tf: Dict[str, List[Dict[str, Any]]], symbol: str = "PAXGUSD", now: Optional[int] = None) -> Dict[str, Any]:
    """Analyse completed 15m bias -> 5m sweep -> 1m displacement/FVG retest."""
    if str(symbol).upper() != "PAXGUSD":
        raise ValueError("Jewels v2 scalp analysis supports PAXGUSD only.")
    now = int(now if now is not None else time.time())
    closed = {
        tf: _closed_candles((candles_by_tf or {}).get(tf, []), tf, now)
        for tf in TIMEFRAMES
    }
    counts = {tf: len(rows) for tf, rows in closed.items()}
    base = {
        "symbol": "PAXGUSD",
        "version": "v2",
        "timeframes": counts,
        "closedCandleOnly": True,
        "bias": "neutral",
        "direction": None,
        "status": "DATA_INSUFFICIENT",
        "stage": "Waiting for completed 15m, 5m and 1m candles",
        "sweep": None,
        "trigger": None,
        "entry": None,
        "stopLoss": None,
        "takeProfit": None,
        "riskReward": None,
        "lastClosed1m": closed["1m"][-1]["time"] if closed["1m"] else None,
        "disclaimer": "Analytical setup only. Not an order or a profitability guarantee.",
    }
    if counts["15m"] < 20 or counts["5m"] < 21 or counts["1m"] < 30:
        return base

    bias = _market_bias(closed["15m"])
    base["bias"] = bias
    if bias == "neutral":
        base.update(status="NO_TRADE", stage="15m bias is not directional")
        return base

    sweep = _find_liquidity_sweep(closed["5m"], bias)
    if not sweep:
        base.update(status="WAITING_FOR_SWEEP", stage=f"Waiting for a confirmed {bias} 5m liquidity sweep")
        return base

    base["direction"] = bias
    base["sweep"] = sweep
    trigger = _find_displacement_fvg(closed["1m"], bias, int(sweep["time"]))
    if not trigger:
        base.update(status="WAITING_FOR_1M_CONFIRMATION", stage="5m sweep confirmed; waiting for 1m displacement and FVG retest")
        return base

    later = [c for c in closed["1m"] if c["time"] > trigger["time"]]
    retest = None
    for candle in later:
        overlaps = candle["low"] <= trigger["high"] and candle["high"] >= trigger["low"]
        holds = candle["close"] >= trigger["mid"] if bias == "bullish" else candle["close"] <= trigger["mid"]
        if overlaps and holds:
            retest = candle
            break
    if not retest:
        base["trigger"] = trigger
        base.update(status="WAITING_FOR_FVG_RETEST", stage="1m displacement/FVG found; waiting for a close-confirmed retest")
        return base

    entry = trigger["mid"]
    sweep_range = max(abs(float(sweep["level"]) - float(sweep["extreme"])), entry * 0.0001)
    stop = float(sweep["extreme"]) - sweep_range * 0.10 if bias == "bullish" else float(sweep["extreme"]) + sweep_range * 0.10
    risk = entry - stop if bias == "bullish" else stop - entry
    if risk <= 0:
        base.update(status="NO_TRADE", stage="Invalid risk geometry; no setup")
        return base
    target = entry + 2.0 * risk if bias == "bullish" else entry - 2.0 * risk
    base.update(
        status="SETUP_CONFIRMED",
        stage="15m bias + 5m sweep + 1m displacement/FVG retest confirmed",
        trigger={**trigger, "retestTime": retest["time"]},
        entry=round(entry, 4),
        stopLoss=round(stop, 4),
        takeProfit=round(target, 4),
        riskReward=2.0,
    )
    return base
