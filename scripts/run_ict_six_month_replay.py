#!/usr/bin/env python3
"""Historical replay of the ICT execution-sequencing branch on checked-in XAUUSD OHLCV.

Decision cadence: every fifth completed 1m candle. All input candles are filtered
by bar-close time before analysis. Signals are filled at the following 1m open.
This is a conservative, sampled replay, not tick-level execution.
"""
from __future__ import annotations
import csv, json, math, statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
import sys

# When invoked as `python scripts/...`, Python puts scripts/ rather than the
# repository root on sys.path. Add the project root so the local package imports.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ict_smc_system.analyzer import QuantAnalyzer

ROOT = Path(__file__).resolve().parents[1] / "data" / "xauusd" / "tickerlayer"
STEP = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}
LIMIT = {"1m": 300, "5m": 180, "15m": 120, "1h": 100}
SCAN_EVERY = 5
TIME_STOP = 240

def load(tf):
    bars = {}
    for path in sorted((ROOT / tf).glob("*.csv")):
        with path.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                ts = int(datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).timestamp())
                bars[ts] = {"time": ts, "open": float(row["open"]), "high": float(row["high"]),
                            "low": float(row["low"]), "close": float(row["close"]),
                            "volume": float(row["volume"]) if row.get("volume") else 0.0}
    return [bars[t] for t in sorted(bars)]

def stats(trades, days):
    if not trades:
        return {"trades": 0, "win_rate_pct": 0, "profit_factor": 0, "net_r": 0,
                "expectancy_r": 0, "max_drawdown_r": 0, "trades_per_day": 0}
    rs = [t["r"] for t in trades]
    gross_win = sum(x for x in rs if x > 0)
    gross_loss = -sum(x for x in rs if x < 0)
    equity = peak = dd = 0.0
    for x in rs:
        equity += x
        peak = max(peak, equity)
        dd = max(dd, peak - equity)
    return {"trades": len(rs), "win_rate_pct": round(100 * sum(x > 0 for x in rs) / len(rs), 2),
            "profit_factor": round(gross_win / gross_loss, 3) if gross_loss else (999 if gross_win else 0),
            "net_r": round(sum(rs), 3), "expectancy_r": round(statistics.mean(rs), 4),
            "max_drawdown_r": round(dd, 3), "trades_per_day": round(len(rs) / max(days, 1), 3)}

def main():
    bars = {tf: load(tf) for tf in STEP}
    if any(not v for v in bars.values()):
        raise SystemExit("Missing one or more required timeframe datasets")
    m1 = bars["1m"]
    close_times = {tf: [b["time"] + STEP[tf] for b in rows] for tf, rows in bars.items()}
    ptr = {tf: 0 for tf in STEP}
    analyzer = QuantAnalyzer()
    trades, active = [], None
    seen_signal = None
    start, end = m1[0]["time"], m1[-1]["time"]
    split = m1[int(len(m1) * 0.70)]["time"]

    for i in range(0, len(m1) - 1, SCAN_EVERY):
        bar = m1[i]
        decision_time = bar["time"] + 60

        # Manage an existing position with each 1m bar, not only scan bars.
        if active:
            for j in range(active["last_i"] + 1, i + 1):
                b = m1[j]
                active["bars"] += 1
                long = active["side"] == "LONG"
                stop_hit = b["low"] <= active["sl"] if long else b["high"] >= active["sl"]
                target_hit = b["high"] >= active["tp"] if long else b["low"] <= active["tp"]
                # If both levels occur in one OHLC candle, assume adverse stop first.
                if stop_hit:
                    active["r"] = -1.0
                    active["exit_reason"] = "STOP"
                    active["exit_time"] = b["time"]
                    trades.append(active); active = None; break
                if target_hit:
                    active["r"] = abs(active["tp"] - active["entry"]) / active["risk"]
                    active["exit_reason"] = "TARGET"
                    active["exit_time"] = b["time"]
                    trades.append(active); active = None; break
                if active["bars"] >= TIME_STOP:
                    move = (b["close"] - active["entry"]) if long else (active["entry"] - b["close"])
                    active["r"] = move / active["risk"]
                    active["exit_reason"] = "TIME"
                    active["exit_time"] = b["time"]
                    trades.append(active); active = None; break
            if active:
                active["last_i"] = i

        if active:
            continue

        frames = {}
        for tf, rows in bars.items():
            p = ptr[tf]
            ct = close_times[tf]
            while p < len(ct) and ct[p] <= decision_time:
                p += 1
            ptr[tf] = p
            frames[tf] = rows[max(0, p - LIMIT[tf]):p]

        # 15m supplies chart/PD context; 1m is the dedicated execution stream.
        if len(frames["15m"]) < 30 or len(frames["1h"]) < 20 or len(frames["1m"]) < 30:
            continue
        try:
            result = analyzer.run_full_analysis(
                current_candles=frames["15m"],
                candles_by_tf={"1m": frames["1m"], "5m": frames["5m"], "1h": frames["1h"]},
                current_tf="15m")
        except Exception as exc:
            raise RuntimeError(f"analysis failed at {datetime.fromtimestamp(decision_time, timezone.utc)}: {exc}") from exc

        plan = result.get("executionPlan") or {}
        if plan.get("status") != "TRIGGERED (LTF MSS Confirmed)":
            continue
        side = plan.get("setupType")
        entry_signal = float(frames["1m"][-1]["close"])
        sl = float(plan["stopLoss"])
        tp = float(plan["takeProfit"])
        fill = m1[i + 1]["open"]
        risk = fill - sl if side == "LONG" else sl - fill
        key = (side, int(plan.get("triggerTime") or 0), int(plan.get("timestamp") or 0))
        if key == seen_signal or risk <= 0:
            continue
        # Reject gaps that invalidate the planned stop/target geometry.
        if (side == "LONG" and not sl < fill < tp) or (side == "SHORT" and not tp < fill < sl):
            continue
        seen_signal = key
        active = {"side": side, "signal_time": decision_time, "entry_time": m1[i+1]["time"],
                  "entry": fill, "signal_close": entry_signal, "sl": sl, "tp": tp,
                  "risk": risk, "bars": 0, "last_i": i+1,
                  "htf_zone": plan.get("htfZone"), "ltf_trigger": plan.get("ltfTrigger"),
                  "confluences": plan.get("confluences", []), "r": 0.0}

    if active:
        last = m1[-1]
        move = (last["close"] - active["entry"]) if active["side"] == "LONG" else (active["entry"] - last["close"])
        active["r"] = move / active["risk"]
        active["exit_reason"] = "DATA_END_MARK"
        active["exit_time"] = last["time"]
        trades.append(active)

    dev = [t for t in trades if t["entry_time"] < split]
    oos = [t for t in trades if t["entry_time"] >= split]
    days_all = max(1, (end - start) // 86400 + 1)
    days_dev = max(1, (split - start) // 86400 + 1)
    days_oos = max(1, (end - split) // 86400 + 1)
    summary = {
        "strategy": "fix/ict-execution-sequencing",
        "data": "TickerLayer XAUUSD OHLCV; 1m/5m/15m/1h",
        "window_utc": [datetime.fromtimestamp(start, timezone.utc).isoformat(), datetime.fromtimestamp(end, timezone.utc).isoformat()],
        "split_70_30_utc": datetime.fromtimestamp(split, timezone.utc).isoformat(),
        "decision_cadence": f"every {SCAN_EVERY} completed 1m bars",
        "execution": "next 1m bar open after scan; one position at a time",
        "intrabar_policy": "stop first when stop and target are both touched in same 1m candle",
        "costs": "not included: no historical bid/ask, spread, commission or slippage in source data",
        "development": stats(dev, days_dev), "out_of_sample": stats(oos, days_oos),
        "combined": stats(trades, days_all),
        "trade_log": trades,
        "limitations": [
            "OHLCV only; intrabar order cannot be resolved exactly",
            "Scan is sampled every five 1m bars, so intermediate signals may be missed",
            "Gross results exclude spread, commission, slippage and financing",
            "No synthetic candles are inserted into missing intervals",
            "Historical replay is not paper trading or live execution"
        ]
    }
    out = Path(__file__).resolve().parents[1] / "reports"
    out.mkdir(exist_ok=True)
    (out / "ict_six_month_replay.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    lines = ["# ICT execution-sequencing — six-month replay", "",
             f"- Window (UTC): {summary['window_utc'][0]} to {summary['window_utc'][1]}",
             f"- 70/30 chronological cutoff: {summary['split_70_30_utc']}",
             f"- Scan cadence: {summary['decision_cadence']}",
             f"- Execution: {summary['execution']}", f"- Costs: {summary['costs']}", "",
             "| Metric | Development | Out-of-sample | Combined |",
             "|---|---:|---:|---:|"]
    for key, label in [("trades","Trades"),("win_rate_pct","Win rate %"),("profit_factor","Profit factor"),
                       ("net_r","Net R"),("expectancy_r","Expectancy R"),("max_drawdown_r","Max drawdown R"),("trades_per_day","Trades/day")]:
        lines.append(f"| {label} | {summary['development'][key]} | {summary['out_of_sample'][key]} | {summary['combined'][key]} |")
    lines += ["", "## Limitations"] + [f"- {x}" for x in summary["limitations"]]
    (out / "ict_six_month_replay.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))

if __name__ == "__main__":
    main()
