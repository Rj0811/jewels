"""Local, deterministic XAUUSD paper-trading ledger.

This module never connects to a broker or sends orders. It replays a completed-bar
sweep/MSS/FVG setup against supplied OHLC candles and persists simulated trades
as JSON. All prices/costs are assumptions supplied by configuration.
"""
from __future__ import annotations

import bisect
import json
import math
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TF_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}


def _ema(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1.0)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1.0 - alpha) * result
    return result


def _atr(rows: list[dict[str, float]], period: int = 14) -> float:
    if len(rows) < period + 1:
        return 0.0
    ranges = []
    for previous, current in zip(rows[:-1], rows[1:]):
        ranges.append(max(current["high"] - current["low"],
                          abs(current["high"] - previous["close"]),
                          abs(current["low"] - previous["close"])))
    return sum(ranges[-period:]) / period


def _hourly_bias(hourly: list[dict[str, float]], cutoff: int) -> str:
    # Only hourly bars whose close time is <= cutoff are eligible.
    closed = [bar for bar in hourly if bar["time"] + 3600 <= cutoff]
    if len(closed) < 55:
        return "neutral"
    closes = [bar["close"] for bar in closed[-60:]]
    e20, e50 = _ema(closes, 20), _ema(closes, 50)
    if e20 is None or e50 is None:
        return "neutral"
    if closes[-1] > e20 > e50:
        return "bullish"
    if closes[-1] < e20 < e50:
        return "bearish"
    return "neutral"


def _fvg_trigger(m1: list[dict[str, float]], times: list[int],
                 start: int, end: int, direction: str) -> dict[str, float] | None:
    left = bisect.bisect_left(times, start)
    right = bisect.bisect_right(times, end)
    for idx in range(max(left, 20), right):
        candle = m1[idx]
        history = m1[max(0, idx - 20):idx]
        prior = m1[max(0, idx - 5):idx]
        if not history or not prior:
            continue
        avg_body = sum(abs(x["close"] - x["open"]) for x in history) / len(history)
        body = abs(candle["close"] - candle["open"])
        if body < avg_body * 1.15 or body < _atr(m1[max(0, idx - 15):idx + 1]) * 0.4:
            continue
        if direction == "bearish":
            low, high = candle["high"], m1[idx - 2]["low"]
            valid = candle["close"] < candle["open"] and candle["close"] < min(x["low"] for x in prior)
        else:
            low, high = m1[idx - 2]["high"], candle["low"]
            valid = candle["close"] > candle["open"] and candle["close"] > max(x["high"] for x in prior)
        if valid and high > low and high - low >= _atr(m1[max(0, idx - 15):idx + 1]) * 0.03:
            return {"time": candle["time"], "low": low, "high": high, "mid": (low + high) / 2}
    return None


def find_paper_setups(bars: dict[str, list[dict[str, float]]], start_after: int | None = None) -> list[dict[str, Any]]:
    """Find completed-bar setups; no incomplete higher-timeframe bar is used."""
    m1, m5, m15, h1 = (bars[key] for key in ("1m", "5m", "15m", "1h"))
    if min(len(m1), len(m5), len(m15), len(h1)) < 60:
        return []
    m1_times = [x["time"] for x in m1]
    setups = []
    used_until = 0
    for i, sweep in enumerate(m5):
        confirm = int(sweep["time"]) + 300
        if confirm <= used_until or i < 10:
            continue
        direction = _hourly_bias(h1, confirm)
        if direction == "neutral":
            continue
        prior5 = m5[i - 10:i]
        if direction == "bearish":
            level = max(x["high"] for x in prior5)
            swept = sweep["high"] > level and sweep["close"] < level
            extreme = sweep["high"]
        else:
            level = min(x["low"] for x in prior5)
            swept = sweep["low"] < level and sweep["close"] > level
            extreme = sweep["low"]
        if not swept:
            continue
        trigger = _fvg_trigger(m1, m1_times, confirm, confirm + 15 * 60 - 60, direction)
        if not trigger:
            continue
        retest = None
        left = bisect.bisect_right(m1_times, int(trigger["time"]))
        right = bisect.bisect_right(m1_times, confirm + 8 * 300 - 60)
        for candle in m1[left:right]:
            if candle["low"] > trigger["high"] or candle["high"] < trigger["low"]:
                continue
            width = max(candle["high"] - candle["low"], 1e-9)
            close_location = (candle["close"] - candle["low"]) / width
            if direction == "bearish":
                rejected = candle["close"] < candle["open"] and candle["close"] <= trigger["mid"] and close_location <= 0.55
            else:
                rejected = candle["close"] > candle["open"] and candle["close"] >= trigger["mid"] and close_location >= 0.45
            if rejected:
                retest = candle
                break
        if retest is None:
            continue
        entry_idx = bisect.bisect_left(m1_times, int(retest["time"]) + 60)
        if entry_idx >= len(m1) or m1[entry_idx]["time"] != int(retest["time"]) + 60:
            continue
        # 15m is context only; use only bars closed by the sweep confirmation.
        closed15 = [x for x in m15 if x["time"] + 900 <= confirm]
        bias15 = "neutral"
        if len(closed15) >= 25:
            closes15 = [x["close"] for x in closed15[-40:]]
            e15 = _ema(closes15, 20)
            if e15 is not None:
                bias15 = "bullish" if closes15[-1] > e15 else "bearish" if closes15[-1] < e15 else "neutral"
        stop_buffer = max(0.15 * _atr([x for x in m5[:i + 1] if x["time"] + 300 <= confirm][-16:]), 0.25)
        entry = float(m1[entry_idx]["open"])
        stop = extreme + stop_buffer if direction == "bearish" else extreme - stop_buffer
        if (direction == "bearish" and stop <= entry) or (direction == "bullish" and stop >= entry):
            continue
        entry_time = int(m1[entry_idx]["time"])
        # Ignore pre-session historical setups without letting them block new paper signals.
        if start_after is not None and entry_time <= start_after:
            continue
        setups.append({
            "direction": direction, "sweep_time": int(sweep["time"]), "sweep_level": level,
            "sweep_extreme": extreme, "trigger_time": int(trigger["time"]),
            "fvg_low": trigger["low"], "fvg_high": trigger["high"],
            "retest_time": int(retest["time"]), "entry_time": entry_time,
            "entry": entry, "stop": stop, "stop_distance": abs(stop - entry),
            "bias_15m": bias15, "counter_15m": bias15 not in (direction, "neutral")
        })
        used_until = int(m1[entry_idx]["time"]) + 240 * 60
    return setups


class PaperTradingLedger:
    """Idempotent JSON-backed ledger for hypothetical trades only."""

    def __init__(self, path: str | Path | None = None,
                 target_points: float = 5.0, spread_points: float = 0.63,
                 time_stop_minutes: int = 240):
        self.path = Path(path or os.environ.get(
            "JEWELS_PAPER_LEDGER", "data/paper_trading/xauusd_trades.json"
        ))
        self.target_points = float(target_points)
        self.spread_points = float(spread_points)
        self.time_stop_minutes = int(time_stop_minutes)

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"schema_version": 1, "mode": "paper_only", "trades": []}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("schema_version") != 1 or not isinstance(data.get("trades"), list):
                raise ValueError("Unsupported paper ledger format")
            return data
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Cannot safely read paper ledger {self.path}: {exc}") from exc

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=self.path.name, dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2, sort_keys=True)
                handle.write("\n")
            os.replace(temp_name, self.path)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)

    def update(self, symbol: str, bars: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
        if not all(bars.get(tf) for tf in TF_SECONDS):
            return self.summary(reason="waiting_for_1m_5m_15m_1h_history")
        ledger = self._read()
        m1 = bars["1m"]
        # Start forward-only paper tracking on the first observed completed 1m bar;
        # never backfill simulated trades from the chart history on startup.
        if "started_at" not in ledger:
            ledger["started_at"] = int(m1[-1]["time"])
        setups = find_paper_setups(bars, start_after=ledger["started_at"])
        existing = {trade["trade_id"]: trade for trade in ledger["trades"]}
        has_open_trade = any(trade["status"] == "OPEN" for trade in existing.values())
        for setup in setups:
            if has_open_trade:
                break  # One simulated position at a time; do not stack entries.
            if setup["entry_time"] <= ledger["started_at"] or setup["entry_time"] > m1[-1]["time"]:
                continue
            trade_id = f"{symbol}:{setup['entry_time']}:{setup['direction']}"
            if trade_id in existing:
                continue
            is_long = setup["direction"] == "bullish"
            target = setup["entry"] + self.target_points if is_long else setup["entry"] - self.target_points
            trade = {
                **setup, "trade_id": trade_id, "symbol": symbol,
                "status": "OPEN", "target": target, "exit_time": None,
                "exit_price": None, "exit_reason": None, "gross_points": None,
                "net_points": None, "spread_assumption_points": self.spread_points,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "simulation": True, "broker_order_sent": False
            }
            existing[trade_id] = trade
            has_open_trade = True

        # Re-evaluate all entries against the available post-entry OHLC path.
        for trade in existing.values():
            if trade["status"] != "OPEN":
                continue
            is_long = trade["direction"] == "bullish"
            path = [c for c in m1 if c["time"] >= trade["entry_time"]]
            for candle in path:
                stop_hit = candle["low"] <= trade["stop"] if is_long else candle["high"] >= trade["stop"]
                target_hit = candle["high"] >= trade["target"] if is_long else candle["low"] <= trade["target"]
                if stop_hit:  # Conservative stop-first rule if both touched in one OHLC bar.
                    trade["exit_reason"], trade["exit_price"], trade["exit_time"] = "STOP", trade["stop"], candle["time"]
                    break
                if target_hit:
                    trade["exit_reason"], trade["exit_price"], trade["exit_time"] = "TARGET", trade["target"], candle["time"]
                    break
                if candle["time"] >= trade["entry_time"] + self.time_stop_minutes * 60:
                    trade["exit_reason"], trade["exit_price"], trade["exit_time"] = "TIME_EXIT", candle["close"], candle["time"]
                    break
            if trade["exit_reason"]:
                gross = trade["exit_price"] - trade["entry"] if is_long else trade["entry"] - trade["exit_price"]
                trade["gross_points"] = round(gross, 4)
                trade["net_points"] = round(gross - self.spread_points, 4)
                trade["r_multiple_net"] = round(trade["net_points"] / trade["stop_distance"], 4) if trade["stop_distance"] else None
                trade["status"] = "CLOSED"

        ledger["trades"] = sorted(existing.values(), key=lambda x: x["entry_time"])
        ledger["updated_at"] = datetime.now(timezone.utc).isoformat()
        ledger["config"] = {
            "strategy": "1h EMA regime + 5m 10-bar sweep + 1m displacement/FVG/retest",
            "target_points": self.target_points, "spread_assumption_points": self.spread_points,
            "time_stop_minutes": self.time_stop_minutes, "ambiguous_bar_policy": "stop_first",
            "execution": "next 1m open after completed rejection candle",
            "ml_filter": "disabled_not_validated"
        }
        self._write(ledger)
        return self.summary(data=ledger)

    def summary(self, reason: str | None = None, data: dict[str, Any] | None = None) -> dict[str, Any]:
        ledger = data or self._read()
        trades = ledger.get("trades", [])
        closed = [t for t in trades if t["status"] == "CLOSED"]
        net = sum(float(t.get("net_points") or 0) for t in closed)
        wins = sum(float(t.get("net_points") or 0) > 0 for t in closed)
        return {
            "mode": "paper_only", "broker_orders_enabled": False,
            "reason": reason, "total_trades": len(trades),
            "open_trades": sum(t["status"] == "OPEN" for t in trades),
            "closed_trades": len(closed), "wins": wins,
            "win_rate_pct": round(100 * wins / len(closed), 2) if closed else None,
            "net_points_after_assumed_spread": round(net, 4),
            "ledger_path": str(self.path), "trades": trades[-100:]
        }
