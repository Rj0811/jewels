"""XAUUSD-only hybrid multi-timeframe scalp analysis (v3).

All decisions use completed candles. A 5m liquidity sweep is not actionable
until its candle has closed; each sweep expires after six 5m bars and can
produce at most one setup. This module is analytical only and never places orders.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
import math
import time

TIMEFRAMES = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}
SWEEP_LOOKBACK = 10
SWEEP_EXPIRY_BARS = 8
TRIGGER_LOOKBACK_1M = 15
RISK_PERCENT = 0.5


def _closed_candles(candles: List[Dict[str, Any]], timeframe: str, now: int) -> List[Dict[str, float]]:
    seconds = TIMEFRAMES[timeframe]
    deduped: Dict[int, Dict[str, float]] = {}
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
            deduped[stamp] = {"time": stamp, **values}
        except (TypeError, ValueError, KeyError, OverflowError):
            continue
    return [deduped[key] for key in sorted(deduped)]


def _ema(values: List[float], period: int) -> float:
    alpha = 2.0 / (period + 1.0)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1.0 - alpha) * result
    return result


def _atr(candles: List[Dict[str, float]], period: int = 14) -> Optional[float]:
    if len(candles) < period + 1:
        return None
    trs = []
    for i in range(1, len(candles)):
        bar, prev = candles[i], candles[i - 1]
        trs.append(max(bar["high"] - bar["low"], abs(bar["high"] - prev["close"]), abs(bar["low"] - prev["close"])))
    return sum(trs[-period:]) / period


def _directional_bias(candles: List[Dict[str, float]]) -> str:
    if len(candles) < 55:
        return "neutral"
    closes = [c["close"] for c in candles]
    ema20 = _ema(closes[-60:], 20)
    ema50 = _ema(closes[-60:], 50)
    prior_ema20 = _ema(closes[-61:-1], 20) if len(closes) >= 61 else ema20
    last = candles[-1]
    if last["close"] > ema20 > ema50:
        return "bullish"
    if last["close"] < ema20 < ema50:
        return "bearish"
    return "neutral"


def _fifteen_minute_alignment(candles: List[Dict[str, float]], direction: str) -> bool:
    if len(candles) < 25:
        return False
    closes = [c["close"] for c in candles]
    ema20 = _ema(closes[-40:], 20)
    last = candles[-1]
    prior_ema20 = _ema(closes[-41:-1], 20)
    if direction == "bullish":
        return last["close"] > ema20 and ema20 > prior_ema20
    return last["close"] < ema20 and ema20 < prior_ema20


def _latest_confirmed_sweep(candles: List[Dict[str, float]], direction: str, decision_time: int) -> Optional[Dict[str, float]]:
    """Return latest sweep only if it closed before decision_time and has not expired."""
    eligible = [c for c in candles if c["time"] + TIMEFRAMES["5m"] <= decision_time]
    if len(eligible) < SWEEP_LOOKBACK + 1:
        return None
    for index in range(len(eligible) - 1, SWEEP_LOOKBACK - 1, -1):
        bar = eligible[index]
        age = len(eligible) - 1 - index
        if age >= SWEEP_EXPIRY_BARS:
            break
        prior = eligible[index - SWEEP_LOOKBACK:index]
        if direction == "bullish":
            level = min(c["low"] for c in prior)
            if bar["low"] < level and bar["close"] > level:
                return {"time": bar["time"], "confirmedAt": bar["time"] + 300,
                        "level": level, "extreme": bar["low"], "close": bar["close"],
                        "ageBars": age}
        else:
            level = max(c["high"] for c in prior)
            if bar["high"] > level and bar["close"] < level:
                return {"time": bar["time"], "confirmedAt": bar["time"] + 300,
                        "level": level, "extreme": bar["high"], "close": bar["close"],
                        "ageBars": age}
    return None


def _find_displacement_fvg(candles: List[Dict[str, float]], direction: str,
                           after_time: int, atr_1m: Optional[float]) -> Optional[Dict[str, float]]:
    """Lock the first valid displacement after the confirmed sweep.

    The trigger must form within 15 one-minute bars after sweep confirmation.
    Returning the earliest valid trigger prevents a later displacement from
    continually replacing the FVG while the strategy waits for its retest.
    """
    eligible_indices = [i for i, candle in enumerate(candles)
                        if candle["time"] > after_time
                        and candle["time"] <= after_time + TRIGGER_LOOKBACK_1M * 60]
    for index in eligible_indices:
        bar = candles[index]
        history = candles[max(0, index - 20):index]
        prior = candles[max(0, index - 5):index]
        if len(history) < 10 or len(prior) < 5:
            continue
        avg_body = sum(abs(c["close"] - c["open"]) for c in history) / len(history)
        body = abs(bar["close"] - bar["open"])
        if avg_body <= 0 or body < avg_body * 1.25:
            continue
        if atr_1m and body < atr_1m * 0.5:
            continue
        if direction == "bullish":
            gap_low, gap_high = candles[index - 2]["high"], bar["low"]
            valid = bar["close"] > bar["open"] and bar["close"] > max(c["high"] for c in prior)
        else:
            gap_low, gap_high = bar["high"], candles[index - 2]["low"]
            valid = bar["close"] < bar["open"] and bar["close"] < min(c["low"] for c in prior)
        gap_size = gap_high - gap_low
        if valid and gap_size > 0 and (not atr_1m or gap_size >= atr_1m * 0.03):
            return {"time": bar["time"], "low": float(gap_low), "high": float(gap_high),
                    "mid": float((gap_low + gap_high) / 2.0),
                    "displacementClose": float(bar["close"]), "size": float(gap_size)}
    return None


def analyze_xauusd_hybrid(candles_by_tf: Dict[str, List[Dict[str, Any]]],
                          symbol: str = "XAUUSD", now: Optional[int] = None) -> Dict[str, Any]:
    if str(symbol).upper() != "XAUUSD":
        raise ValueError("Jewels v3 hybrid analysis supports XAUUSD only.")
    now = int(now if now is not None else time.time())
    closed = {tf: _closed_candles((candles_by_tf or {}).get(tf, []), tf, now) for tf in TIMEFRAMES}
    counts = {tf: len(rows) for tf, rows in closed.items()}
    base = {
        "symbol": "XAUUSD", "version": "v3", "style": "hybrid",
        "riskPercent": RISK_PERCENT, "timeframes": counts, "closedCandleOnly": True,
        "lastClosed1m": closed["1m"][-1]["time"] if closed["1m"] else None,
        "bias1h": "neutral", "bias15m": "neutral", "direction": None,
        "status": "DATA_INSUFFICIENT", "stage": "Waiting for completed 1H, 15m, 5m and 1m candles",
        "sweep": None, "trigger": None, "entry": None, "stopLoss": None,
        "partialTakeProfit": None, "takeProfit": None, "riskReward": None,
        "setupExpiresAt": None, "disclaimer": "Analysis only. Moderate test risk is 0.5% per trade; not an order or a profitability guarantee."
    }
    if counts["1h"] < 55 or counts["15m"] < 25 or counts["5m"] < 21 or counts["1m"] < 40:
        return base

    decision_time = now
    bias_1h = _directional_bias(closed["1h"])
    base["bias1h"] = bias_1h
    if bias_1h == "neutral":
        base.update(status="NO_TRADE", stage="1H regime is neutral or ranging")
        return base
    if not _fifteen_minute_alignment(closed["15m"], bias_1h):
        base["bias15m"] = "unaligned"
        base.update(status="NO_TRADE", stage="15m structure does not confirm the 1H regime")
        return base
    base["bias15m"] = bias_1h
    base["direction"] = bias_1h

    sweep = _latest_confirmed_sweep(closed["5m"], bias_1h, decision_time)
    if not sweep:
        base.update(status="WAITING_FOR_SWEEP", stage=f"Waiting for a fresh, closed {bias_1h} 5m liquidity sweep")
        return base
    base["sweep"] = sweep
    base["setupExpiresAt"] = sweep["confirmedAt"] + SWEEP_EXPIRY_BARS * 300

    one_minute_after_confirmation = [c for c in closed["1m"] if c["time"] >= sweep["confirmedAt"]]
    atr1 = _atr(closed["1m"])
    trigger = _find_displacement_fvg(one_minute_after_confirmation, bias_1h,
                                     sweep["confirmedAt"] - 60, atr1)
    if not trigger:
        base.update(status="WAITING_FOR_1M_CONFIRMATION", stage="5m sweep closed; waiting for fresh 1m displacement/FVG")
        return base
    if trigger["time"] >= base["setupExpiresAt"]:
        base.update(status="NO_TRADE", stage="Sweep expired before 1m displacement")
        return base
    base["trigger"] = trigger

    retest = None
    for candle in one_minute_after_confirmation:
        if candle["time"] <= trigger["time"] or candle["time"] + 60 > now:
            continue
        if candle["time"] >= base["setupExpiresAt"]:
            continue
        overlaps = candle["low"] <= trigger["high"] and candle["high"] >= trigger["low"]
        candle_range = max(candle["high"] - candle["low"], 1e-9)
        close_location = (candle["close"] - candle["low"]) / candle_range
        holds_mid = candle["close"] >= trigger["mid"] if bias_1h == "bullish" else candle["close"] <= trigger["mid"]
        rejection = (candle["close"] > candle["open"] and close_location >= 0.55) if bias_1h == "bullish" else (candle["close"] < candle["open"] and close_location <= 0.45)
        if overlaps and holds_mid and rejection:
            retest = candle
            break
    if not retest:
        if now >= base["setupExpiresAt"]:
            base.update(status="NO_TRADE", stage="Sweep setup expired without a valid FVG retest")
        else:
            base.update(status="WAITING_FOR_FVG_RETEST", stage="Waiting for a close-confirmed directional FVG rejection")
        return base

    atr5 = _atr(closed["5m"])
    entry = trigger["mid"]
    buffer = max((atr5 or 0.0) * 0.15, entry * 0.00005)
    stop = float(sweep["extreme"]) - buffer if bias_1h == "bullish" else float(sweep["extreme"]) + buffer
    risk = entry - stop if bias_1h == "bullish" else stop - entry
    if risk <= 0:
        base.update(status="NO_TRADE", stage="Invalid stop geometry")
        return base
    partial = entry + risk if bias_1h == "bullish" else entry - risk
    target = entry + 2.0 * risk if bias_1h == "bullish" else entry - 2.0 * risk
    base.update(status="SETUP_CONFIRMED",
                stage="1H regime + 15m structure + closed 5m sweep + 1m displacement/FVG rejection confirmed",
                trigger={**trigger, "retestTime": retest["time"], "retestClose": retest["close"]},
                entry=round(entry, 2), stopLoss=round(stop, 2),
                partialTakeProfit=round(partial, 2), takeProfit=round(target, 2),
                riskReward=2.0, breakEvenAfterPartial=True,
                setupExpiresAt=base["setupExpiresAt"])
    return base
