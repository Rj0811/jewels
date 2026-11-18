"""Live XAUUSD event detection and deterministic trade-verification primitives.

Uses completed OHLCV candles only. No order placement. Telegram/OpenAI credentials
are read exclusively from environment variables by the server layer.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
import math


def _valid(c: Dict[str, Any]) -> bool:
    try:
        vals = [float(c[k]) for k in ("open", "high", "low", "close")]
        return all(math.isfinite(v) for v in vals) and vals[1] >= max(vals[0], vals[3]) and vals[2] <= min(vals[0], vals[3])
    except (KeyError, TypeError, ValueError):
        return False


def _sweep(candles: List[Dict[str, Any]], lookback: int = 20) -> Optional[Dict[str, Any]]:
    """Detect a wick through prior range followed by a close back inside."""
    if len(candles) < lookback + 1:
        return None
    prior = candles[-lookback-1:-1]
    bar = candles[-1]
    if not all(_valid(c) for c in prior + [bar]):
        return None
    buy_side = max(float(c["high"]) for c in prior)
    sell_side = min(float(c["low"]) for c in prior)
    high, low, close = float(bar["high"]), float(bar["low"]), float(bar["close"])
    if high > buy_side and close < buy_side:
        return {"kind": "BUY_SIDE_LIQUIDITY_SWEEP", "direction": "bearish",
                "level": buy_side, "extreme": high, "close": close,
                "time": int(bar.get("time", 0)), "timeframe": "1m"}
    if low < sell_side and close > sell_side:
        return {"kind": "SELL_SIDE_LIQUIDITY_SWEEP", "direction": "bullish",
                "level": sell_side, "extreme": low, "close": close,
                "time": int(bar.get("time", 0)), "timeframe": "1m"}
    return None


def _displacement(candles: List[Dict[str, Any]], direction: str) -> bool:
    if len(candles) < 15:
        return False
    bar = candles[-1]
    ranges = [float(c["high"]) - float(c["low"]) for c in candles[-15:-1] if _valid(c)]
    if not ranges:
        return False
    body = abs(float(bar["close"]) - float(bar["open"]))
    avg_range = sum(ranges) / len(ranges)
    aligned = (bar["close"] > bar["open"]) if direction == "bullish" else (bar["close"] < bar["open"])
    return aligned and body >= max(avg_range * 1.2, 1e-9)


def _structure_shift(candles: List[Dict[str, Any]], direction: str, lookback: int = 10) -> bool:
    if len(candles) < lookback + 2:
        return False
    prior = candles[-lookback-1:-1]
    last = candles[-1]
    if not all(_valid(c) for c in prior + [last]):
        return False
    if direction == "bullish":
        return float(last["close"]) > max(float(c["high"]) for c in prior)
    return float(last["close"]) < min(float(c["low"]) for c in prior)


def analyze_market_events(candles_by_tf: Dict[str, List[Dict[str, Any]]],
                          symbol: str = "XAUTUSD") -> Dict[str, Any]:
    """Return event and trade-verification candidates from live candle snapshots."""
    one = candles_by_tf.get("1m") or []
    five = candles_by_tf.get("5m") or []
    fifteen = candles_by_tf.get("15m") or []
    hourly = candles_by_tf.get("1h") or []
    if len(one) < 22:
        return {"status": "insufficient_data", "symbol": symbol, "events": [], "verification": None}

    sweep = _sweep(one)
    events: List[Dict[str, Any]] = []
    if sweep:
        events.append(sweep)

    # Structure context is calculated from completed bars; report alignment, not a forced bias.
    five_bias = "bullish" if len(five) >= 12 and _structure_shift(five, "bullish") else (
        "bearish" if len(five) >= 12 and _structure_shift(five, "bearish") else "neutral")
    h1_bias = "bullish" if len(hourly) >= 12 and float(hourly[-1]["close"]) > float(hourly[-12]["close"]) else (
        "bearish" if len(hourly) >= 12 and float(hourly[-1]["close"]) < float(hourly[-12]["close"]) else "neutral")

    if sweep:
        events.append({"kind": "LIQUIDITY_EVENT", "direction": sweep["direction"],
                       "level": sweep["level"], "time": sweep["time"],
                       "five_minute_structure": five_bias, "hourly_context": h1_bias})

    verification = None
    if sweep:
        direction = sweep["direction"]
        disp = _displacement(one, direction)
        mss = _structure_shift(one, direction)
        # Trade is only "forming" when displacement and a close-confirmed local structure break both exist.
        # It remains unconfirmed until a subsequent retrace/rejection is observed.
        ready = bool(disp and mss)
        verification = {
            "status": "SETUP_FORMING" if ready else "WAIT_FOR_CONFIRMATION",
            "direction": direction,
            "sweep_level": sweep["level"],
            "sweep_extreme": sweep["extreme"],
            "displacement_confirmed": disp,
            "one_minute_structure_shift": mss,
            "five_minute_structure": five_bias,
            "fifteen_minute_bars_available": len(fifteen),
            "hourly_context": h1_bias,
            "entry_confirmed": False,
            "missing": [name for name, ok in (
                ("displacement", disp), ("1m structure shift", mss),
                ("post-shift FVG retest and rejection", False)
            ) if not ok],
            "instruction": "WAIT; this alert is not an entry signal. Confirm a post-shift retest/rejection and calculate costs before any manual decision."
        }
    return {"status": "ok", "symbol": symbol, "events": events, "verification": verification}


def format_telegram_alert(result: Dict[str, Any]) -> List[Dict[str, str]]:
    """Build concise event and verification messages; server performs deduplication."""
    symbol = result.get("symbol", "XAUTUSD")
    messages: List[Dict[str, str]] = []
    for event in result.get("events", []):
        if event.get("kind") == "BUY_SIDE_LIQUIDITY_SWEEP":
            title = "BUY-SIDE LIQUIDITY SWEPT"
        elif event.get("kind") == "SELL_SIDE_LIQUIDITY_SWEEP":
            title = "SELL-SIDE LIQUIDITY SWEPT"
        else:
            title = "LIQUIDITY EVENT"
        messages.append({"type": "event", "text":
            f"JEWELS | {symbol}\n{title}\nDirection: {event.get('direction')}\n"
            f"Level: {event.get('level', 0):.2f}\nTime (UTC): {event.get('time')}\n"
            "Alert only — no order has been placed."})
    v = result.get("verification")
    if v:
        missing = ", ".join(v.get("missing", [])) or "none"
        messages.append({"type": "verification", "text":
            f"JEWELS | {symbol} TRADE CHECK\nStatus: {v['status']}\n"
            f"Direction: {v['direction']}\nSweep: {v['sweep_level']:.2f}\n"
            f"1m displacement: {'yes' if v['displacement_confirmed'] else 'no'}\n"
            f"1m structure shift: {'yes' if v['one_minute_structure_shift'] else 'no'}\n"
            f"5m structure: {v['five_minute_structure']} | 1h context: {v['hourly_context']}\n"
            f"Missing: {missing}\n" + (("AI review: " + str(result.get("ai_review", {}).get("summary", "")) + "\\n") if result.get("ai_review") else "") + "WAIT — no entry is confirmed. Manual verification required."})
    return messages
