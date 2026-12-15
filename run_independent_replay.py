"""Research-only replay of existing strategy engines on completed candles."""
import argparse
import json
import time
import math
import copy
from ict_smc_system.reaction_profiles import PROFILES
from collections import Counter
import pandas as pd
from ict_smc_system.analyzer import QuantAnalyzer
from ict_smc_system.data_engine import DataEngine
from ict_smc_system.backtester import SMCBacktester
from ict_smc_system.pro_trader_brain import ProTraderBrain
from ict_smc_system.strategy_signal import StrategySignal
from ict_smc_system.opportunity_manager import OpportunityRiskManager
from run_xauusd_simulation import load_xauusd_dataset

MODES = ("reversal", "continuation", "scalping", "msnr", "qml", "ote_po3", "combined")

def completed_frames(raw):
    frames = {}
    for tf in ("1m", "3m", "5m", "15m", "1h", "4h"):
        frame = DataEngine.resample_candles(raw, tf)
        frame = frame.set_index("bar_close_time")
        frames[tf] = DataEngine.validate_ohlcv(frame)
    return frames

def candle_records(frame):
    records = frame.to_dict("records")
    for record, stamp in zip(records, frame.index):
        record["time"] = int(stamp.timestamp())
    return records

def choose(signals, mode, now, seen, counts=None):
    if counts is None:
        counts = Counter()
    eligible = []
    for s in signals:
        counts["candidate_plans"] += 1
        if not str(s.get("status", "")).startswith("TRIGGERED"):
            counts["not_triggered"] += 1
            continue
        if mode != "combined" and s.get("strategy") != mode:
            counts["other_strategy"] += 1
            continue
        trigger = s.get("triggerTime")
        available = s.get("timestamp")
        if available != now:
            counts["timestamp_mismatch"] += 1
            continue
        if trigger is None or trigger > available:
            counts["invalid_setup_time"] += 1
            continue
        e, sl, tp = (s.get(k) for k in ("entryPrice", "stopLoss", "takeProfit"))
        if None in (e, sl, tp) or not all(math.isfinite(v) for v in (e, sl, tp)):
            continue
        direction = s.get("direction")
        if not ((direction == "LONG" and sl < e < tp) or (direction == "SHORT" and tp < e < sl)):
            continue
        key = (s.get("strategy"), direction, trigger, s.get("executionTimeframe"))
        if key not in seen:
            eligible.append((s, key))
        else:
            counts["duplicate_setup"] += 1
    if not eligible:
        return None
    s, key = eligible[0]
    seen.add(key)
    return s

def replay(raw, mode, bars=0, history=600, warmup_days=14, days=2, profile_name='strict'):
    frames = completed_frames(raw)
    tf = "1m" if mode in ("scalping", "combined") else "5m"
    start_time = raw.index[0] + pd.Timedelta(days=warmup_days)
    end_time = start_time + pd.Timedelta(days=days)
    out = frames[tf].loc[(frames[tf].index >= start_time) & (frames[tf].index < end_time)].copy()
    if bars:
        out = out.iloc[:bars]
    if out.empty:
        raise ValueError("No candles in evaluation window")
    out["signal"] = "HOLD"
    out["strategy"] = mode
    out["setup_time"] = float("nan")
    out["available_time"] = float("nan")
    for col in ("entry_price", "stop_loss", "take_profit", "risk_reward"):
        out[col] = float("nan")
    analyzer = QuantAnalyzer()
    brain = ProTraderBrain()
    seen, counts = set(), Counter()
    records = {k: candle_records(v) for k, v in frames.items()}
    cache = {}
    original_analyze = analyzer.analyze_tf
    def cached_analyze(df, label="15m"):
        key = (label, len(df), df.index[0], df.index[-1]) if len(df) else (label, 0)
        if key not in cache:
            cache[key] = original_analyze(df, label)
            counts["analysis_cache_miss"] += 1
        else:
            counts["analysis_cache_hit"] += 1
        return copy.deepcopy(cache[key])
    analyzer.analyze_tf = cached_analyze
    for i, t in enumerate(out.index):
        if len(cache) > 64:
            cache.clear()
        counts["evaluated"] += 1
        windows = {}
        slices = {}
        for k, f in frames.items():
            end = f.index.searchsorted(t, side="right")
            start = max(0, end-history)
            windows[k] = records[k][start:end]
            slices[k] = f.iloc[start:end]
        if mode in ("msnr", "qml", "ote_po3"):
            current = slices["5m"]
            res = analyzer.analyze_tf(current, "5m")
            higher = [analyzer.analyze_tf(slices[k], k) for k in ("15m", "1h", "4h") if len(slices[k]) >= 10]
            all_res = [res] + higher
            atr = float(analyzer.engine.compute_atr(current).ffill().iloc[-1])
            levels = [z for a in higher for z in a.get("msnrLevels", [])]
            counts["raw_msnr_levels"] += len(levels)
            if mode == "qml":
                levels = [z for z in levels if z.get("type") == "QML"]
            elif mode == "msnr":
                levels = [z for z in levels if z.get("type") in ("A_RESISTANCE", "V_SUPPORT")]
            counts["selected_msnr_levels"] += len(levels)
            result = brain.evaluate("5m", current, res, atr,
                [z for a in all_res for z in a.get("orderBlocks", [])],
                [z for a in all_res for z in a.get("fvg", [])],
                [z for a in all_res for z in a.get("liquidityPools", [])], levels, diagnostics=counts, profile=PROFILES[profile_name])
            signals = []
            for plan in result.get("candidates", []):
                if mode == "ote_po3" and not any(c in ("OTE Fib 61.8-78.6%", "PO3 distribution") for c in plan.get("confluences", [])):
                    counts["reject_ote_po3_confluence"] += 1
                    continue
                signal = StrategySignal.from_execution_plan(plan, strategy=mode)
                if signal:
                    signals.append(signal.to_dict())
        else:
            result = analyzer.run_full_analysis(windows[tf], windows, tf)
            signals = result.get("strategySignals", [])
            if mode == "combined":
                signals = result.get("opportunityCandidates", [])
            elif mode == "reversal":
                signals = [s for s in signals if s.get("status") != "TRIGGERED_MSNR"]
        if not signals:
            counts['no_candidate'] += 1
        signal = choose(signals, mode, int(t.timestamp()), seen, counts)
        if signal:
            counts["signals"] += 1
            out.loc[t, "setup_time"] = signal["triggerTime"]
            out.loc[t, "available_time"] = signal["timestamp"]
            out.loc[t, ["signal", "strategy", "entry_price", "stop_loss", "take_profit", "risk_reward"]] = [
                "BUY" if signal["direction"] == "LONG" else "SELL", signal["strategy"],
                signal["entryPrice"], signal["stopLoss"], signal["takeProfit"], signal["riskReward"]]
        if i % 250 == 0:
            print(mode, i, dict(counts), flush=True)
    return out, counts

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=MODES, required=True)
    p.add_argument("--bars", type=int, default=0)
    p.add_argument("--days", type=int, default=2)
    p.add_argument("--warmup-days", type=int, default=14)
    p.add_argument("--profile", choices=tuple(PROFILES), default="strict")
    args = p.parse_args()
    raw = load_xauusd_dataset("1m")
    started = time.monotonic()
    signals, counts = replay(raw, args.mode, args.bars, warmup_days=args.warmup_days, days=args.days, profile_name=args.profile)
    result = SMCBacktester().run_backtest(signals)
    result["trades_df"].to_csv("trades.csv", index=False)
    signals.to_csv("signals.csv")
    report = {"mode": args.mode, "profile": args.profile, "bars": len(signals), "start": str(signals.index[0]), "end": str(signals.index[-1]), "seconds": time.monotonic()-started, "counts": dict(counts), "summary": result["summary"]}
    with open("report.json", "w") as f:
        json.dump(report, f, indent=2, default=str)
    print(json.dumps(report, indent=2, default=str))

if __name__ == "__main__":
    main()
