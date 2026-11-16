#!/usr/bin/env python3
"""External-liquidity and range-regime filter experiment for XAUUSD.

Reuses the exact sweep-scalp entry/exit mechanics from the prior experiment.
Only the liquidity qualification and regime filters vary. Research only.
"""
from __future__ import annotations
import json, statistics, sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_xauusd_sweep_scalp_backtest as base

OUT = Path("reports/xauusd_external_liquidity_range_filter.json")
SPREADS = (0.0, 0.63)
TARGETS = (5, 10)


def daily_levels(m5, sweep_time):
    days = defaultdict(list)
    for b in m5:
        day = datetime.fromtimestamp(b["time"], timezone.utc).date().isoformat()
        if b["time"] < sweep_time:
            days[day].append(b)
    current_day = datetime.fromtimestamp(sweep_time, timezone.utc).date().isoformat()
    prior_days = [d for d in sorted(days) if d < current_day]
    if not prior_days:
        return None
    rows = days[prior_days[-1]]
    return max(x["high"] for x in rows), min(x["low"] for x in rows), prior_days[-1]


def confirmed_hourly_swings(h1, sweep_time, max_age_days=5):
    """2-left/2-right pivots, usable only after the two right bars have closed."""
    highs, lows = [], []
    for j in range(2, len(h1)-2):
        confirm_time = h1[j+2]["time"] + 3600
        if confirm_time > sweep_time:
            break
        if sweep_time - confirm_time > max_age_days * 86400:
            continue
        window = h1[j-2:j+3]
        if h1[j]["high"] == max(x["high"] for x in window) and sum(x["high"] == h1[j]["high"] for x in window) == 1:
            highs.append((confirm_time, h1[j]["high"]))
        if h1[j]["low"] == min(x["low"] for x in window) and sum(x["low"] == h1[j]["low"] for x in window) == 1:
            lows.append((confirm_time, h1[j]["low"]))
    return highs, lows


def adx14(rows):
    if len(rows) < 30:
        return None
    plus_dm, minus_dm, trs = [], [], []
    for i in range(1, len(rows)):
        cur, prev = rows[i], rows[i-1]
        up = cur["high"] - prev["high"]
        down = prev["low"] - cur["low"]
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
        trs.append(max(cur["high"]-cur["low"], abs(cur["high"]-prev["close"]), abs(cur["low"]-prev["close"])))
    dx = []
    for end in range(14, len(trs)+1):
        tr = sum(trs[end-14:end])
        if tr <= 0:
            continue
        p = 100 * sum(plus_dm[end-14:end]) / tr
        m = 100 * sum(minus_dm[end-14:end]) / tr
        dx.append(100 * abs(p-m) / max(p+m, 1e-12))
    return sum(dx[-14:]) / min(14, len(dx)) if dx else None


def atr_series(rows, period=14):
    values = []
    for i in range(period, len(rows)):
        window = rows[i-period:i+1]
        values.append(base.atr(window, period))
    return values


def regime_features(h1, decision_time):
    rows = [x for x in h1 if x["time"] + 3600 <= decision_time]
    if len(rows) < 60:
        return {"adx": None, "atr_ratio": None, "efficiency": None}
    adx = adx14(rows[-80:])
    atrs = atr_series(rows[-70:])
    atr_ratio = (atrs[-1] / statistics.median(atrs[-50:])) if len(atrs) >= 50 and statistics.median(atrs[-50:]) > 0 else None
    lookback = 10
    net = abs(rows[-1]["close"] - rows[-1-lookback]["close"])
    path = sum(abs(rows[k]["close"] - rows[k-1]["close"]) for k in range(len(rows)-lookback, len(rows)))
    efficiency = net / path if path > 0 else 0.0
    return {"adx": adx, "atr_ratio": atr_ratio, "efficiency": efficiency}


def qualify_external(setup, bars):
    m5, h1 = bars["5m"], bars["1h"]
    sweep = next((b for b in m5 if b["time"] == setup["sweep_time"]), None)
    if sweep is None:
        return None
    day = daily_levels(m5, setup["sweep_time"])
    pdh_pdl = False
    if day:
        pdh, pdl, prior_day = day
        current_day_prior = [b for b in m5 if
            datetime.fromtimestamp(b["time"], timezone.utc).date() ==
            datetime.fromtimestamp(setup["sweep_time"], timezone.utc).date()
            and b["time"] < setup["sweep_time"]]
        if setup["direction"] == "bearish":
            untouched = not any(b["high"] > pdh for b in current_day_prior)
            pdh_pdl = untouched and sweep["high"] > pdh and sweep["close"] < pdh
        else:
            untouched = not any(b["low"] < pdl for b in current_day_prior)
            pdh_pdl = untouched and sweep["low"] < pdl and sweep["close"] > pdl
    sh, sl = confirmed_hourly_swings(h1, setup["sweep_time"])
    swing = False
    if setup["direction"] == "bearish":
        for confirmed_at, level in sh:
            not_previously_taken = not any(
                b["high"] > level for b in m5
                if confirmed_at <= b["time"] < setup["sweep_time"])
            if not_previously_taken and sweep["high"] > level and sweep["close"] < level:
                swing = True
                break
    else:
        for confirmed_at, level in sl:
            not_previously_taken = not any(
                b["low"] < level for b in m5
                if confirmed_at <= b["time"] < setup["sweep_time"])
            if not_previously_taken and sweep["low"] < level and sweep["close"] > level:
                swing = True
                break
    regime = regime_features(h1, setup["sweep_time"] + 300)
    return {
        **setup,
        "external_pdh_pdl": pdh_pdl,
        "external_1h_swing": swing,
        "external_any": pdh_pdl or swing,
        **{f"regime_{k}": v for k, v in regime.items()}
    }


def select(name, x):
    adx, er, atrr = x["regime_adx"], x["regime_efficiency"], x["regime_atr_ratio"]
    enough = adx is not None and er is not None and atrr is not None
    if name == "baseline": return True
    if name == "baseline_adx_ge_18": return enough and adx >= 18
    if name == "baseline_efficiency_ge_0_20": return enough and er >= 0.20
    if name == "baseline_atr_ratio_ge_0_70": return enough and atrr >= 0.70
    if name == "baseline_combined_trend_regime": return enough and adx >= 18 and er >= 0.20 and atrr >= 0.70
    if name == "previous_day_external": return x["external_pdh_pdl"]
    if name == "confirmed_1h_swing_external": return x["external_1h_swing"]
    if name == "any_external": return x["external_any"]
    if name == "external_adx_ge_18": return x["external_any"] and enough and adx >= 18
    if name == "external_efficiency_ge_0_20": return x["external_any"] and enough and er >= 0.20
    if name == "external_atr_ratio_ge_0_70": return x["external_any"] and enough and atrr >= 0.70
    if name == "external_combined_trend_regime": return x["external_any"] and enough and adx >= 18 and er >= 0.20 and atrr >= 0.70
    if name == "external_avoid_any_range_flag": return x["external_any"] and enough and adx >= 18 and er >= 0.20
    raise KeyError(name)


def main():
    bars = {tf: base.load(tf) for tf in base.TFSEC}
    if any(not bars[k] for k in bars):
        raise SystemExit("Missing timeframe data")
    setups = base.find_setups(bars)
    enriched = [q for s in setups if (q := qualify_external(s, bars)) is not None]
    m1 = bars["1m"]
    start, end = m1[0]["time"], m1[-1]["time"]
    split = m1[int(len(m1)*0.70)]["time"]
    days = max(1, (end-start)//86400+1)
    devdays = max(1, (split-start)//86400+1)
    testdays = max(1, (end-split)//86400+1)
    variants = [
        "baseline", "baseline_adx_ge_18", "baseline_efficiency_ge_0_20",
        "baseline_atr_ratio_ge_0_70", "baseline_combined_trend_regime",
        "previous_day_external", "confirmed_1h_swing_external", "any_external",
        "external_adx_ge_18", "external_efficiency_ge_0_20",
        "external_atr_ratio_ge_0_70", "external_combined_trend_regime",
    ]
    report = {
        "strategy": "Existing sweep scalp entry/exit mechanics; external liquidity and range filters only",
        "dataset_window_utc": [datetime.fromtimestamp(start, timezone.utc).isoformat(), datetime.fromtimestamp(end, timezone.utc).isoformat()],
        "oos_start_utc": datetime.fromtimestamp(split, timezone.utc).isoformat(),
        "bar_counts": {k: len(v) for k,v in bars.items()},
        "baseline_candidates": len(setups),
        "external_any_candidates": sum(x["external_any"] for x in enriched),
        "external_pdh_pdl_candidates": sum(x["external_pdh_pdl"] for x in enriched),
        "external_1h_swing_candidates": sum(x["external_1h_swing"] for x in enriched),
        "definitions": {
            "previous_day": "Prior available UTC trading-day high/low; sweep and close back inside.",
            "hourly_swing": "Unique 2-left/2-right 1h pivot, available only after both right-hand bars close, max age five days.",
            "adx": "1h ADX(14), range veto threshold 18.",
            "efficiency": "10-bar 1h close displacement divided by total absolute close path; range veto below 0.20.",
            "atr_ratio": "Current 1h ATR(14) divided by median of latest 50 ATR(14) values; compression veto below 0.70.",
            "execution": "Inherited unchanged from run_xauusd_sweep_scalp_backtest.py; next 1m open, fixed 5/10 points, sweep-extreme stop, 240m timeout, one position, stop-first ambiguity.",
            "costs": "0 and 0.63 points sensitivity only; 0.63 is not a historical average spread."
        },
        "results": {}
    }
    for variant in variants:
        chosen = setups if variant == "baseline" else [x for x in enriched if select(variant, x)]
        for target in TARGETS:
            for spread in SPREADS:
                trades = base.evaluate(chosen, m1, target, spread)
                dev = [x for x in trades if x["entry_time"] < split]
                oos = [x for x in trades if x["entry_time"] >= split]
                report["results"][f"{variant}_target_{target}_spread_{spread}"] = {
                    "candidate_setups": len(chosen),
                    "development_70pct": base.metrics(dev, devdays),
                    "out_of_sample_30pct": base.metrics(oos, testdays),
                    "combined": base.metrics(trades, days)
                }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
