"""
ICT / SMC Quant Analysis Bridge.
Connects the Python quant engine (ict_smc_system) to the Jewels Web Dashboard.
Acts as the Single Source of Truth for pattern recognition and multi-timeframe analysis.
"""

from typing import Dict, List, Any, Optional
import datetime
import numpy as np
import pandas as pd

from .patterns import (
    SMCPatternEngine,
    Direction,
    SwingType,
    SwingPoint,
    OrderBlock,
    FVG,
    MSS,
    DealingRange,
    LiquidityPool
)
from .msnr import MSNREngine, MSNRStatus
from .data_engine import DailyNarrativeEngine
from .strategy_signal import StrategySignal
import os
from .continuation_engine import ContinuationStrategyEngine
from .scalping_engine import ScalpingStrategyEngine
from .regime_engine import DataDrivenTradeScorer
from .pro_trader_brain import ProTraderBrain
from .opportunity_manager import OpportunityRiskManager


def candles_to_df(candles: List[Dict[str, Any]]) -> pd.DataFrame:
    """Converts a list of candle dicts to a clean, indexed Pandas DataFrame."""
    if not candles:
        return pd.DataFrame(columns=['open', 'high', 'low', 'close', 'volume', 'time'])
    
    df = pd.DataFrame(candles)
    for col in ['open', 'high', 'low', 'close', 'volume']:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')
        else:
            df[col] = 0.0

    if 'time' in df.columns:
        df['time'] = pd.to_numeric(df['time'], errors='coerce')
        df.index = pd.to_datetime(df['time'], unit='s')
    
    df = df.sort_index()
    return df


def ts_to_sec(ts: Any) -> int:
    """Converts a pandas Timestamp or number to integer Unix seconds."""
    if isinstance(ts, (pd.Timestamp, pd.DatetimeIndex)):
        return int(ts.timestamp())
    try:
        return int(float(ts))
    except Exception:
        return 0


def compute_rolling_stddev_bands(df: pd.DataFrame, period: int = 20) -> Optional[Dict[str, Any]]:
    """Computes statistical rolling Standard Deviation bands (mean +/- 1σ, 2σ, 3σ)."""
    if df is None or len(df) < period:
        return None
    closes = df['close']
    means = closes.rolling(period).mean()
    stds = closes.rolling(period).std(ddof=0)

    series: Dict[str, List[Dict[str, Any]]] = {
        "mean": [], "plus1": [], "plus2": [], "plus3": [],
        "minus1": [], "minus2": [], "minus3": []
    }
    for ts, m, sd in zip(df.index, means.values, stds.values):
        if np.isnan(m) or np.isnan(sd):
            continue
        t = ts_to_sec(ts)
        m_f = float(m)
        sd_f = float(sd)
        series["mean"].append({"time": t, "value": m_f})
        series["plus1"].append({"time": t, "value": m_f + sd_f})
        series["plus2"].append({"time": t, "value": m_f + 2.0 * sd_f})
        series["plus3"].append({"time": t, "value": m_f + 3.0 * sd_f})
        series["minus1"].append({"time": t, "value": m_f - sd_f})
        series["minus2"].append({"time": t, "value": m_f - 2.0 * sd_f})
        series["minus3"].append({"time": t, "value": m_f - 3.0 * sd_f})

    if not series["mean"]:
        return None

    return {
        "current": {
            "mean": series["mean"][-1]["value"],
            "plus1": series["plus1"][-1]["value"],
            "plus2": series["plus2"][-1]["value"],
            "plus3": series["plus3"][-1]["value"],
            "minus1": series["minus1"][-1]["value"],
            "minus2": series["minus2"][-1]["value"],
            "minus3": series["minus3"][-1]["value"],
        },
        "series": series
    }


def enrich_manipulation_sd(
    manip: Optional[Dict[str, Any]],
    current_price: float,
    fvgs: List[Dict[str, Any]],
    obs: List[Dict[str, Any]],
    breakers: List[Dict[str, Any]],
    liquidity: List[Dict[str, Any]],
    msnr_levels: List[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """Tags SD projection targets with SMC/MSNR confluences and classifies current price zone."""
    if not manip:
        return None

    lvls = manip["levels"]
    is_bear = manip["direction"] == "bearish"
    confluence: Dict[str, List[str]] = {}
    level_tol = 0.0010  # 0.10% exact point proximity
    box_tol = 0.0005    # 0.05% margin around zone boxes

    for key in ("-1", "-1.5", "-2", "-2.5", "-4"):
        target = lvls.get(key)
        if not target or target <= 0:
            confluence[key] = []
            continue
        tags: List[str] = []

        for m in msnr_levels:
            if not m.get("broken") and m.get("status") == "FRESH" and abs(target - m["price"]) / target <= level_tol:
                lbl = f"{m.get('tf', '')} {m['type'].replace('_RESISTANCE', '-Res').replace('_SUPPORT', '-Sup')}".strip()
                if lbl not in tags:
                    tags.append(lbl)
        for f in fvgs:
            if not f.get("broken") and not f.get("mitigated"):
                in_box = (f["low"] * (1 - box_tol) <= target <= f["high"] * (1 + box_tol))
                if in_box and f"{f.get('tf', '')} FVG".strip() not in tags:
                    tags.append(f"{f.get('tf', '')} FVG".strip())
        for b in breakers:
            if not b.get("broken") and not b.get("mitigated") and (b["low"] * (1 - box_tol) <= target <= b["high"] * (1 + box_tol)):
                lbl = f"{b.get('tf', '')} BRK".strip()
                if lbl not in tags:
                    tags.append(lbl)
        for ob in obs:
            if not ob.get("broken") and not ob.get("mitigated") and (ob["low"] * (1 - box_tol) <= target <= ob["high"] * (1 + box_tol)):
                lbl = f"{ob.get('tf', '')} OB".strip()
                if lbl not in tags:
                    tags.append(lbl)
        for lp in liquidity:
            if not lp.get("swept") and abs(target - lp["price"]) / target <= level_tol:
                lbl = "BSL" if lp["type"] == "buy_side" else "SSL"
                if lbl not in tags:
                    tags.append(lbl)

        confluence[key] = tags[:3]

    ote_lo, ote_hi = manip.get("sniperOteZone", [0.0, 0.0])
    if (is_bear and current_price > lvls["1.0"]) or (not is_bear and current_price < lvls["1.0"]):
        zone = "Invalidated (>1.0 Leg)"
    elif ote_lo <= current_price <= ote_hi:
        zone = "AOX OTE Sniper Zone (61.8–78.6%)"
    elif (is_bear and current_price >= lvls["0.0"]) or (not is_bear and current_price <= lvls["0.0"]):
        zone = "Inside Leg (0.0 – 1.0)"
    else:
        bands = [
            ("0.0 to -1.0 SD", lvls["0.0"], lvls["-1"]),
            ("-1.0 to -1.5 SD", lvls["-1"], lvls["-1.5"]),
            ("-1.5 to -2.0 SD", lvls["-1.5"], lvls["-2"]),
            ("-2.0 to -2.5 SD (Sweet Spot)", lvls["-2"], lvls["-2.5"]),
            ("-2.5 to -4.0 SD", lvls["-2.5"], lvls["-4"]),
        ]
        zone = "Beyond -4.0 SD (Exhausted)"
        for label, b_start, b_end in bands:
            if (is_bear and b_start >= current_price >= b_end) or (not is_bear and b_start <= current_price <= b_end):
                zone = label
                break

    enriched = dict(manip)
    enriched["confluence"] = confluence
    enriched["currentZone"] = zone
    return enriched


def _has_recent_directional_choch(
    events: List[Dict[str, Any]], direction: str, latest_index: int, max_age_bars: int = 4
) -> bool:
    """Require a recent CHoCH (not BOS) aligned with the 4H POI direction."""
    if direction not in ("bullish", "bearish") or latest_index < 0:
        return False
    for event in events or []:
        if event.get("type") != "CHoCH" or event.get("direction") != direction:
            continue
        try:
            age = latest_index - int(event.get("index", -1))
        except (TypeError, ValueError):
            continue
        if 0 <= age <= max_age_bars:
            return True
    return False


def _select_post_choch_fvg_retest(
    current_df: pd.DataFrame,
    fvgs: List[Dict[str, Any]],
    choch_event: Dict[str, Any],
    direction: str,
) -> Optional[Dict[str, Any]]:
    """Select an unbroken FVG formed after CHoCH, retested, then rejected on the latest candle."""
    if current_df is None or len(current_df) < 2 or direction not in ("bullish", "bearish"):
        return None

    choch_time = ts_to_sec(choch_event.get("time", 0))
    latest = current_df.iloc[-1]
    latest_open = float(latest["open"])
    latest_close = float(latest["close"])

    for fvg in sorted(fvgs, key=lambda item: ts_to_sec(item.get("time", 0)), reverse=True):
        if fvg.get("type") != direction or fvg.get("broken") or fvg.get("mitigated"):
            continue
        fvg_time = ts_to_sec(fvg.get("time", 0))
        # The imbalance must be created strictly after the CHoCH event, not at the
        # swing's startTime (which predates the actual structure break).
        if fvg_time <= choch_time:
            continue

        low, high = float(fvg["low"]), float(fvg["high"])
        if high < low:
            low, high = high, low
        mid = float(fvg.get("midPrice", (low + high) / 2.0))
        post_fvg = [i for i, ts in enumerate(current_df.index) if ts_to_sec(ts) > fvg_time]
        if not post_fvg:
            continue

        # Require at least one subsequent candle to trade back into the FVG.
        retested = any(
            float(current_df["low"].iloc[i]) <= high
            and float(current_df["high"].iloc[i]) >= low
            for i in post_fvg
        )
        if not retested:
            continue

        # Entry is only confirmed when the latest completed candle rejects the
        # FVG in the intended direction. A wick-only touch is not sufficient.
        bullish_rejection = direction == "bullish" and latest_close > latest_open and latest_close > mid
        bearish_rejection = direction == "bearish" and latest_close < latest_open and latest_close < mid
        if bullish_rejection or bearish_rejection:
            return fvg

    return None


def build_execution_plan(
    current_tf: str,
    current_price: float,
    current_df: pd.DataFrame,
    curr_atr: float,
    current_res: Dict[str, Any],
    mtf_obs: List[Dict[str, Any]],
    mtf_breakers: List[Dict[str, Any]],
    mtf_fvgs: List[Dict[str, Any]],
    all_liquidity: List[Dict[str, Any]],
    all_msnr: List[Dict[str, Any]],
    pd_dict: Optional[Dict[str, Any]],
    kz_dict: Dict[str, Any],
    manip_sd: Optional[Dict[str, Any]],
    trend: str
) -> Optional[Dict[str, Any]]:
    """
    Top-Down HTF -> LTF Execution Model with Strict Invalidation Stop Loss.
    1. Identifies whether price recently engaged an active HTF/MTF POI (Fresh MSNR, OB, Breaker, FVG, or -2/-2.5 SD).
    2. Checks the active LTF (e.g. 1m/5m) for a confirming CHoCH/MSS displacement + FVG/OB entry.
    3. Anchors SL strictly beyond the LTF manipulation sweep extreme (not the wide HTF box).
    """
    if current_df is None or len(current_df) < 10 or current_price <= 0:
        return None

    n = len(current_df)
    recent_window = min(5, n)
    recent_high = float(current_df['high'].iloc[-recent_window:].max())
    recent_low = float(current_df['low'].iloc[-recent_window:].min())
    last_ts = ts_to_sec(current_df.index[-1])

    # Scalp-calibrated SL bounds per timeframe (tight LTF invalidation instead of wide HTF boxes)
    tf_lower = current_tf.lower()
    if tf_lower in ("1m", "3m"):
        max_pct = 0.0018
        atr_mult = 2.2
    elif tf_lower == "5m":
        max_pct = 0.0025
        atr_mult = 2.0
    elif tf_lower in ("15m", "30m"):
        max_pct = 0.0035
        atr_mult = 2.0
    else:
        max_pct = 0.0060
        atr_mult = 1.8

    min_stop = max(curr_atr * 0.45, current_price * 0.0003)
    max_scalp_sl = max(min_stop * 1.4, min(curr_atr * atr_mult if curr_atr > 0 else current_price * max_pct, current_price * max_pct))
    est_scalp_sl = max(min_stop, min(curr_atr * 1.35 if curr_atr > 0 else current_price * (max_pct * 0.65), max_scalp_sl))

    # Collect HTF/MTF candidate POIs (fallback to current TF if none exist on higher TFs)
    tf_weights = {
        "1m": 1, "3m": 2, "5m": 3, "15m": 4, "30m": 5,
        "1h": 6, "2h": 7, "4h": 8, "6h": 9, "12h": 10, "1d": 11, "1w": 12
    }
    curr_w = tf_weights.get(current_tf.lower(), 4)

    engaged: List[Dict[str, Any]] = []
    monitoring: List[Dict[str, Any]] = []

    def add_poi(direction: str, low: float, high: float, label: str, tf: str, score: int):
        w = tf_weights.get(str(tf).lower(), curr_w)
        if high < low:
            low, high = high, low
        pad_low = low * 0.9994
        pad_high = high * 1.0006
        poi = {
            "direction": direction,
            "low": float(low),
            "high": float(high),
            "label": label,
            "tf": tf,
            "priority": w * 10 + score
        }
        if recent_high >= pad_low and recent_low <= pad_high:
            engaged.append(poi)
        else:
            dist = abs(current_price - ((low + high) / 2.0)) / current_price
            poi["dist"] = dist
            monitoring.append(poi)

    for m in all_msnr:
        if m.get("broken"):
            continue
        is_htf = m.get("isHTF", False) or curr_w >= 8
        if not is_htf:
            continue
        lvl_type = m.get("type", "")
        is_res = (m.get("direction") == "bearish") if m.get("direction") in ("bearish", "bullish") else (lvl_type in ("A_RESISTANCE", "SBR"))
        direction = "bearish" if is_res else "bullish"
        p = float(m["price"])
        wp = float(m.get("wickPrice", p))
        lo = min(p, wp)
        hi = max(p, wp)
        if abs(hi - lo) / max(p, 1.0) < 0.0006:
            lo = p * 0.9994
            hi = p * 1.0006
        fresh_bonus = 5 if m.get("status") == "FRESH" else 1
        t_short = {"A_RESISTANCE": "A-Res", "V_SUPPORT": "V-Sup"}.get(lvl_type, lvl_type)
        add_poi(direction, lo, hi, f"{m.get('tf', '').upper()} {t_short} [{m.get('status', 'TESTED')}]", m.get("tf", current_tf), fresh_bonus)

    for ob in mtf_obs:
        if not ob.get("broken") and not ob.get("mitigated"):
            add_poi(ob["type"], ob["low"], ob["high"], f"{str(ob.get('tf', '')).upper()} OB", ob.get("tf", ""), 4)

    for bb in mtf_breakers:
        if not bb.get("broken") and not bb.get("mitigated"):
            d = "bullish" if "bullish" in bb.get("type", "") else "bearish"
            add_poi(d, bb["low"], bb["high"], f"{str(bb.get('tf', '')).upper()} Breaker", bb.get("tf", ""), 4)

    for f in mtf_fvgs:
        if not f.get("broken") and not f.get("mitigated"):
            add_poi(f["type"], f["low"], f["high"], f"{str(f.get('tf', '')).upper()} FVG", f.get("tf", ""), 3)

    if manip_sd and manip_sd.get("levels"):
        lvls = manip_sd["levels"]
        # Reversal sweet spot (-2.0 to -2.5 SD) opposes the exhausted move
        rev_dir = "bullish" if manip_sd["direction"] == "bearish" else "bearish"
        sd_lo = min(lvls["-2"], lvls["-2.5"])
        sd_hi = max(lvls["-2"], lvls["-2.5"])
        add_poi(rev_dir, sd_lo, sd_hi, f"{current_tf.upper()} -2/-2.5 SD Sweet Spot", current_tf, 2)

    struct_events = current_res.get("structure", {}).get("events", [])
    ltf_fvgs = [f for f in current_res.get("fvg", []) if not f.get("broken") and not f.get("mitigated")]
    ltf_obs = [o for o in current_res.get("orderBlocks", []) if not o.get("broken") and not o.get("mitigated")]
    kz_name = kz_dict.get("currentSession", "Off-Session") if kz_dict else "Off-Session"

    all_fvgs = ltf_fvgs + mtf_fvgs
    sd_levels = (manip_sd or {}).get("levels") or {}

    def choose_tp(is_long: bool, entry: float, sl: float) -> float:
        risk = abs(entry - sl)
        min_tp_dist = max(risk * 1.8, curr_atr * 1.2, current_price * 0.0008)
        max_tp_dist = max(risk * 3.5, min_tp_dist * 1.25)
        if is_long:
            pools = [p["price"] for p in all_liquidity if not p.get("swept") and p["type"] == "buy_side" and entry + min_tp_dist <= p["price"] <= entry + max_tp_dist]
            msnr_t = [m["price"] for m in all_msnr if not m.get("broken") and m["type"] in ("A_RESISTANCE", "SBR") and entry + min_tp_dist <= m["price"] <= entry + max_tp_dist]
            fvg_t = [f["low"] for f in all_fvgs if f["type"] == "bearish" and entry + min_tp_dist <= f["low"] <= entry + max_tp_dist]
            sd_t = [float(v) for k, v in sd_levels.items() if k in ("-1", "-1.5", "-2") and entry + min_tp_dist <= float(v) <= entry + max_tp_dist]
            cands = pools + msnr_t + fvg_t + sd_t
            return float(min(cands)) if cands else float(entry + risk * 2.5)
        else:
            pools = [p["price"] for p in all_liquidity if not p.get("swept") and p["type"] == "sell_side" and entry - max_tp_dist <= p["price"] <= entry - min_tp_dist]
            msnr_t = [m["price"] for m in all_msnr if not m.get("broken") and m["type"] in ("V_SUPPORT", "RBS") and entry - max_tp_dist <= m["price"] <= entry - min_tp_dist]
            fvg_t = [f["high"] for f in all_fvgs if f["type"] == "bullish" and entry - max_tp_dist <= f["high"] <= entry - min_tp_dist]
            sd_t = [float(v) for k, v in sd_levels.items() if k in ("-1", "-1.5", "-2") and entry - max_tp_dist <= float(v) <= entry - min_tp_dist]
            cands = pools + msnr_t + fvg_t + sd_t
            return float(max(cands)) if cands else float(entry - risk * 2.5)

    pd_z = str(pd_dict.get("currentZone", "")).upper() if pd_dict else ""
    pd_pct = float(pd_dict.get("percentage", 50.0)) if pd_dict else 50.0

    if engaged:
        engaged.sort(key=lambda x: x["priority"], reverse=True)
        for poi in engaged:
            is_long = poi["direction"] == "bullish"

            # Strict Premium / Discount Filter: Never buy in Premium (>52%), never sell in Discount (<48%)
            if is_long and (pd_z == "PREMIUM" or pd_pct > 52.0):
                continue
            if (not is_long) and (pd_z == "DISCOUNT" or pd_pct < 48.0):
                continue

            # Strict Structural Reversal: Require genuine CHoCH (Change of Character), NEVER BOS alone!
            chochs = [
                e for e in struct_events
                if e.get("type") == "CHoCH"
                and e.get("direction") == poi["direction"]
                and (n - 1 - int(e.get("index", 0))) <= 15
            ]
            if not chochs:
                continue

            trigger_ev = chochs[-1]
            e_idx = int(trigger_ev.get("index", n - 1))
            micro_idx = max(0, n - 6)
            # Require a genuine post-CHoCH FVG, a later revisit into that gap,
            # and a completed directional rejection candle before entry.
            rf = _select_post_choch_fvg_retest(current_df, ltf_fvgs, trigger_ev, poi["direction"])
            if rf is None:
                continue

            entry = current_price
            ltf_tag = f"{current_tf} {trigger_ev['type']} + FVG retest rejection"
            atr_pad = max(curr_atr * 0.25, current_price * 0.00015)
            confluences = ["HTF POI", f"{current_tf.upper()} CHoCH", "LTF FVG retest rejection"]
            if rf["low"] <= current_price <= rf["high"]:
                entry = current_price
            elif is_long and rf["high"] < current_price and rf["midPrice"] >= float(current_df['low'].iloc[micro_idx:].min()):
                entry = float(rf["midPrice"])
            elif (not is_long) and rf["low"] > current_price and rf["midPrice"] <= float(current_df['high'].iloc[micro_idx:].max()):
                entry = float(rf["midPrice"])
            sl_anchor = (float(rf["low"]) - atr_pad) if is_long else (float(rf["high"]) + atr_pad)

            # Tally Confluences
            if (is_long and (pd_z == "DISCOUNT" or pd_pct <= 45.0)) or ((not is_long) and (pd_z == "PREMIUM" or pd_pct >= 55.0)):
                confluences.append("Deep " + ("Discount" if is_long else "Premium"))
            if manip_sd and "Sweet Spot" in str(manip_sd.get("currentZone", "")):
                confluences.append("-2/-2.5 SD")
            if kz_name != "Off-Session":
                confluences.append(kz_name)
            if "FRESH" in poi.get("label", ""):
                confluences.append("Fresh HTF Level")

            # A+ Sniper Filter: Require at least 4 out of 6 institutional confluences!
            if len(confluences) < 4:
                continue

            if is_long:
                sl = sl_anchor
                if entry - sl < min_stop:
                    sl = entry - min_stop
                if entry - sl > max_scalp_sl:
                    sl = entry - max_scalp_sl
                risk = entry - sl
            else:
                sl = sl_anchor
                if sl - entry < min_stop:
                    sl = entry + min_stop
                if sl - entry > max_scalp_sl:
                    sl = entry + max_scalp_sl
                risk = sl - entry

            if risk > 0:
                tp = choose_tp(is_long, entry, sl)
                # Skip if TP or SL was already hit in candles after the trigger event
                post_df = current_df.iloc[e_idx + 1:] if e_idx + 1 < n else None
                if post_df is not None and len(post_df) > 0:
                    post_hi = float(post_df['high'].max())
                    post_lo = float(post_df['low'].min())
                    already_done = (post_hi >= tp or post_lo <= sl) if is_long else (post_lo <= tp or post_hi >= sl)
                    if already_done:
                        continue
                rr = abs(tp - entry) / risk
                if rr >= 2.0:
                    kz_note = f" [{kz_name}]" if kz_name != "Off-Session" else ""
                    return {
                        "setupType": "LONG" if is_long else "SHORT",
                        "status": "TRIGGERED (LTF MSS Confirmed)",
                        "htfZone": poi["label"],
                        "ltfTrigger": ltf_tag,
                        "tf": poi["tf"],
                        "entryPrice": round(entry, 4),
                        "stopLoss": round(sl, 4),
                        "takeProfit": round(tp, 4),
                        "riskReward": f"{rr:.2f} R",
                        "confluenceScore": f"{len(confluences)}/6",
                        "confluences": confluences,
                        "triggerTime": int(trigger_ev.get("time") or last_ts),
                        "timestamp": last_ts,
                        "rationale": f"Tapped {poi['label']} -> {ltf_tag} ({len(confluences)}/6 confluences){kz_note} | Strict Scalp SL."
                    }

        # Engaged HTF POI but waiting on LTF CHoCH/MSS (Stalking mode)
        # Select the engaged POI that matches Premium/Discount to avoid conflicting signals
        aligned_engaged = [
            p for p in engaged
            if (p["direction"] == "bullish" and (pd_z == "DISCOUNT" or pd_pct <= 52.0))
            or (p["direction"] == "bearish" and (pd_z == "PREMIUM" or pd_pct >= 48.0))
        ]
        poi = aligned_engaged[0] if aligned_engaged else engaged[0]
        is_long = poi["direction"] == "bullish"
        entry = current_price
        sl = (entry - est_scalp_sl) if is_long else (entry + est_scalp_sl)
        tp = choose_tp(is_long, entry, sl)
        risk = abs(entry - sl)
        rr = (abs(tp - entry) / risk) if risk > 0 else 2.5
        return {
            "setupType": "LONG" if is_long else "SHORT",
            "status": "WAITING_LTF_CONFIRM",
            "htfZone": poi["label"],
            "ltfTrigger": f"Await {current_tf} CHoCH in {'Discount' if is_long else 'Premium'}",
            "tf": poi["tf"],
            "entryPrice": round(entry, 4),
            "stopLoss": round(sl, 4),
            "takeProfit": round(tp, 4),
            "riskReward": f"{rr:.2f} R",
            "triggerTime": last_ts,
            "timestamp": last_ts,
            "rationale": f"Price inside {poi['label']} — stalking for {current_tf} CHoCH + FVG displacement (A+ Confluence required)."
        }

    # Not currently inside an HTF POI -> show nearest aligned HTF POI being monitored
    if monitoring:
        pd_zone = pd_dict.get("currentZone", "") if pd_dict else ""
        aligned = [
            m for m in monitoring
            if (trend == "bullish" and m["direction"] == "bullish")
            or (trend == "bearish" and m["direction"] == "bearish")
            or (pd_zone == "PREMIUM" and m["direction"] == "bearish")
            or (pd_zone == "DISCOUNT" and m["direction"] == "bullish")
        ]
        target_list = aligned if aligned else monitoring
        poi = min(target_list, key=lambda m: (m["dist"], -m["priority"]))
        is_long = poi["direction"] == "bullish"
        entry = float(poi["high"] if is_long else poi["low"])
        sl = float(entry - est_scalp_sl if is_long else entry + est_scalp_sl)
        tp = choose_tp(is_long, entry, sl)
        risk = abs(entry - sl)
        rr = (abs(tp - entry) / risk) if risk > 0 else 2.5
        return {
            "setupType": "LONG" if is_long else "SHORT",
            "status": "MONITORING_POI",
            "htfZone": poi["label"],
            "ltfTrigger": f"Wait approach + {current_tf} MSS",
            "tf": poi["tf"],
            "entryPrice": round(entry, 4),
            "stopLoss": round(sl, 4),
            "takeProfit": round(tp, 4),
            "riskReward": f"{rr:.2f} R",
            "triggerTime": last_ts,
            "timestamp": last_ts,
            "rationale": f"Stalking {poi['label']} for price approach and {current_tf} CHoCH confirmation."
        }

    return None


class ReversalStrategyEngine:
    """Strategy-engine boundary around the established reversal implementation.

    The underlying rules intentionally remain in build_execution_plan during
    Phase 1. Later phases can replace this adapter without changing callers.
    """

    strategy_name = "reversal"

    def generate_signal(self, **analysis_inputs) -> Optional[Dict[str, Any]]:
        return build_execution_plan(**analysis_inputs)

    def analyze(self, **analysis_inputs):
        """Evaluate the established reversal rules and return the shared signal type."""
        plan = self.generate_signal(**analysis_inputs)
        return StrategySignal.from_execution_plan(plan, strategy=self.strategy_name)

    def generate_typed_signal(self, **analysis_inputs):
        """Backward-compatible alias for callers adopting the typed contract."""
        return self.analyze(**analysis_inputs)


class QuantAnalyzer:
    """
    Unified Quant Analysis Service.
    Runs institutional pattern recognition on OHLCV market data.
    """

    def __init__(self):
        self.engine = SMCPatternEngine(
            swing_left_bars=3,
            swing_right_bars=3,
            displacement_threshold=1.2,
            fvg_min_gap_pct=0.00015
        )
        self.msnr_engine = MSNREngine(swing_window=2, rel_tolerance=0.0010)
        self.pro_brain = ProTraderBrain()
        self.trade_scorer = DataDrivenTradeScorer()
        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        csv_path = os.path.join(root_dir, "xauusd_6m_simulation_trades.csv")
        journal_path = os.path.join(root_dir, "logs", "trades.json")
        self.trade_scorer.fit_from_csv(csv_path, journal_path=journal_path)
        self.reversal_engine = ReversalStrategyEngine()

    def analyze_tf(self, df: pd.DataFrame, tf_label: str = "15m") -> Dict[str, Any]:
        """Runs full SMC pattern recognition on a single timeframe DataFrame."""
        if len(df) < 10:
            return {
                "swings": [],
                "orderBlocks": [],
                "breakerBlocks": [],
                "fvg": [],
                "mssEvents": [],
                "liquidityPools": [],
                "dealingRange": None
            }

        # 1. Swings
        swings = self.engine.detect_swings(df)

        # 2. FVGs
        fvgs = self.engine.detect_fvgs(df)

        # 3. MSS / CHoCH / BOS
        mss_events = self.engine.detect_mss(df, swings)

        # 4. Order Blocks & Breakers
        raw_obs = self.engine.detect_order_blocks(df, mss_events, fvgs)

        # Separate active OBs and detect Breaker Blocks (failed OBs)
        closes = df['close'].values
        highs = df['high'].values
        lows = df['low'].values
        times = df.index
        n = len(df)

        order_blocks = []
        breaker_blocks = []

        for ob in raw_obs:
            is_bull = ob.direction == Direction.BULLISH
            broken = False

            # Check if broken by subsequent candle close
            for i in range(ob.candle_index + 1, n):
                c = float(closes[i])
                t = times[i]
                if is_bull and c < ob.bottom:
                    broken = True
                    # Bullish OB broken downward -> Bearish Breaker (acts as resistance)
                    bb_mitigated = False
                    bb_broken = False
                    for j in range(i + 1, n):
                        if float(highs[j]) >= ob.bottom:
                            bb_mitigated = True
                        if float(closes[j]) > ob.top:
                            bb_broken = True
                            break
                    breaker_blocks.append({
                        "type": "bearish_breaker",
                        "high": float(ob.top),
                        "low": float(ob.bottom),
                        "time": ts_to_sec(ob.confirmed_time or ob.candle_time),
                    "originTime": ts_to_sec(ob.candle_time),
                        "brokenTime": ts_to_sec(t),
                        "tf": tf_label,
                        "mitigated": bb_mitigated,
                        "broken": bb_broken
                    })
                    break
                elif not is_bull and c > ob.top:
                    broken = True
                    # Bearish OB broken upward -> Bullish Breaker (acts as support)
                    bb_mitigated = False
                    bb_broken = False
                    for j in range(i + 1, n):
                        if float(lows[j]) <= ob.top:
                            bb_mitigated = True
                        if float(closes[j]) < ob.bottom:
                            bb_broken = True
                            break
                    breaker_blocks.append({
                        "type": "bullish_breaker",
                        "high": float(ob.top),
                        "low": float(ob.bottom),
                        "time": ts_to_sec(ob.candle_time),
                        "brokenTime": ts_to_sec(t),
                        "tf": tf_label,
                        "mitigated": bb_mitigated,
                        "broken": bb_broken
                    })
                    break

            if not broken:
                order_blocks.append({
                    "id": ob.id,
                    "type": "bullish" if is_bull else "bearish",
                    "high": float(ob.top),
                    "low": float(ob.bottom),
                    "time": ts_to_sec(ob.candle_time),
                    "tf": tf_label,
                    "strength": float(ob.displacement_ratio),
                    "mitigated": bool(ob.mitigated),
                    "lifecycle": ob.lifecycle,
                    "touchedTime": ts_to_sec(ob.touched_time) if ob.touched_time is not None else None,
                    "filledTime": ts_to_sec(ob.filled_time) if ob.filled_time is not None else None,
                    "invalidatedTime": ts_to_sec(ob.invalidated_time) if ob.invalidated_time is not None else None,
                    "broken": ob.invalidated_time is not None
                })

        # 5. Formatted FVGs (with body-close invalidation check)
        formatted_fvgs = []
        for f in fvgs:
            is_bull_fvg = f.direction == Direction.BULLISH
            fvg_broken = False
            for j in range(f.created_index + 1, n):
                if is_bull_fvg and float(closes[j]) < f.bottom:
                    fvg_broken = True
                    break
                elif not is_bull_fvg and float(closes[j]) > f.top:
                    fvg_broken = True
                    break
            formatted_fvgs.append({
                "id": f.id,
                "type": "bullish" if is_bull_fvg else "bearish",
                "high": float(f.top),
                "low": float(f.bottom),
                "midPrice": float(f.midpoint),
                "time": ts_to_sec(f.created_time),
                "mitigated": bool(f.mitigated),
                    "lifecycle": f.lifecycle,
                    "touchedTime": ts_to_sec(f.touched_time) if f.touched_time is not None else None,
                    "filledTime": ts_to_sec(f.filled_time) if f.filled_time is not None else None,
                    "invalidatedTime": ts_to_sec(f.invalidated_time) if f.invalidated_time is not None else None,
                "broken": fvg_broken,
                "tf": tf_label
            })

        # 6. Formatted Structure Events (BOS / CHoCH)
        formatted_structure = []
        trend = "neutral"
        for m in mss_events:
            is_bull = m.direction == Direction.BULLISH
            ev_type = m.event_type
            trend = "bullish" if is_bull else "bearish"
            formatted_structure.append({
                "type": ev_type,
                "displaced": m.displaced,
                "direction": "bullish" if is_bull else "bearish",
                "levelPrice": float(m.broken_swing.price),
                "breakPrice": float(m.break_price),
                "price": float(m.broken_swing.price),
                "startTime": ts_to_sec(m.broken_swing.timestamp),
                "time": ts_to_sec(m.timestamp),
                "index": int(m.index),
                "startIndex": int(m.broken_swing.index)
            })

        # 7. Liquidity Pools
        raw_pools = self.engine.detect_liquidity_pools(df, swings)
        liquidity_pools = []
        for p in raw_pools:
            liquidity_pools.append({
                "price": float(p.price),
                "type": "buy_side" if p.type == "BSL" else "sell_side",
                "time": ts_to_sec(p.timestamp),
                "touches": int(p.touch_count),
                "swept": bool(p.swept),
                "sweptTime": ts_to_sec(p.swept_time) if p.swept_time is not None else None,
                "raidTime": ts_to_sec(p.raid_time) if p.raid_time is not None else None,
                "tf": tf_label
            })

        # 8. Dealing Range (OTE & Premium/Discount)
        dr = self.engine.calculate_dealing_range(swings, df=df, mss_events=mss_events)
        dealing_range_dict = None
        if dr:
            dealing_range_dict = {
                "swingHigh": float(dr.swing_high),
                "swingLow": float(dr.swing_low),
                "equilibrium": float(dr.equilibrium),
                "ote618": float(dr.ote_618),
                "ote705": float(dr.ote_705),
                "ote786": float(dr.ote_786),
                "direction": "bullish" if dr.direction == Direction.BULLISH else "bearish",
                "anchorTime": ts_to_sec(dr.anchor_time) if dr.anchor_time is not None else None
            }

        # 9. Manipulation-Leg Standard Deviation (AOX / ICT STDV)
        manip_sd = self.engine.detect_manipulation_sd(df, swings, mss_events=mss_events)
        manip_sd_dict = None
        if manip_sd:
            manip_sd_dict = {
                "direction": manip_sd.direction,
                "legStartTime": ts_to_sec(manip_sd.leg_start_time),
                "legEndTime": ts_to_sec(manip_sd.leg_end_time),
                "mssTime": ts_to_sec(manip_sd.mss_time) if manip_sd.mss_time is not None else None,
                "legHigh": float(manip_sd.leg_high),
                "legLow": float(manip_sd.leg_low),
                "legSize": float(manip_sd.leg_size),
                "sweptLiquidity": bool(manip_sd.swept_liquidity),
                "mssType": manip_sd.mss_type,
                "levels": manip_sd.levels,
                "hitLevels": manip_sd.hit_levels,
                "sniperOteZone": [float(manip_sd.sniper_ote_zone[0]), float(manip_sd.sniper_ote_zone[1])]
            }

        # 10. Malaysian Support & Resistance (MSNR) Key Levels
        raw_msnr = self.msnr_engine.detect_msnr_levels(df, tf=tf_label)
        formatted_msnr = []
        for ml in raw_msnr:
            formatted_msnr.append({
                "price": float(ml.price),
                "wickPrice": float(ml.wick_price),
                "type": ml.level_type.value,
                "direction": getattr(ml, "direction", "neutral"),
                "status": ml.status.value,
                "time": ts_to_sec(ml.confirmed_time or ml.timestamp),
                "originTime": ts_to_sec(ml.timestamp),
                "testCount": int(ml.test_count),
                "firstTouchTime": ts_to_sec(ml.first_touch_time) if ml.first_touch_time is not None else None,
                "broken": bool(ml.status == MSNRStatus.BROKEN),
                "tf": tf_label
            })

        return {
            "orderBlocks": order_blocks,
            "breakerBlocks": breaker_blocks,
            "fvg": formatted_fvgs,
            "structure": {
                "events": formatted_structure,
                "trend": trend
            },
            "liquidityPools": liquidity_pools,
            "dealingRange": dealing_range_dict,
            "manipulationSD": manip_sd_dict,
            "msnrLevels": formatted_msnr
        }

    def run_full_analysis(
        self,
        current_candles: List[Dict[str, Any]],
        candles_by_tf: Dict[str, List[Dict[str, Any]]],
        current_tf: str = "15m"
    ) -> Dict[str, Any]:
        """
        Executes complete top-down multi-timeframe analysis.
        Calculates current timeframe patterns + cascading higher-timeframe zones.
        """
        # A. Current timeframe analysis
        current_df = candles_to_df(current_candles)
        current_res = self.analyze_tf(current_df, current_tf)

        current_price = float(current_df['close'].iloc[-1]) if len(current_df) > 0 else 0.0

        # B. Multi-Timeframe zones (HTF: 1h, 4h, 1d, etc.)
        mtf_order_blocks = []
        mtf_breaker_blocks = []
        mtf_fvg = []
        mtf_liquidity = []
        mtf_msnr = []

        tf_weights = {
            "1m": 1, "3m": 2, "5m": 3, "15m": 4, "30m": 5,
            "1h": 6, "2h": 7, "4h": 8, "6h": 9, "12h": 10, "1d": 11, "1w": 12
        }
        current_weight = tf_weights.get(current_tf.lower(), 4)

        for tf, tf_candles in (candles_by_tf or {}).items():
            if tf.lower() == current_tf.lower():
                continue
            tf_weight = tf_weights.get(tf.lower(), 4)
            # Rule: Lower timeframes must NEVER be included when viewing a higher timeframe chart
            if tf_weight < current_weight:
                continue
            is_htf = True

            tf_df = candles_to_df(tf_candles)
            if len(tf_df) < 10:
                continue

            tf_res = self.analyze_tf(tf_df, tf)

            for ob in tf_res["orderBlocks"]:
                ob["isHTF"] = is_htf
                ob["tfWeight"] = tf_weight
                mtf_order_blocks.append(ob)

            for bb in tf_res["breakerBlocks"]:
                bb["isHTF"] = is_htf
                bb["tfWeight"] = tf_weight
                mtf_breaker_blocks.append(bb)

            for f in tf_res["fvg"]:
                f["isHTF"] = is_htf
                f["tfWeight"] = tf_weight
                mtf_fvg.append(f)

            for lp in tf_res["liquidityPools"]:
                lp["isHTF"] = is_htf
                lp["tfWeight"] = tf_weight
                mtf_liquidity.append(lp)

            for ml in tf_res["msnrLevels"]:
                ml_copy = dict(ml)
                ml_copy["isHTF"] = is_htf
                ml_copy["tfWeight"] = tf_weight
                mtf_msnr.append(ml_copy)

        # C. ICT dealing range, Kill Zones & MSS formatting
        dr = current_res["dealingRange"]
        ote_dict = None
        pd_dict = None
        if dr and dr["swingHigh"] > dr["swingLow"]:
            ote_dict = {
                "ote618": dr["ote618"],
                "ote705": dr["ote705"],
                "ote786": dr["ote786"],
                "direction": "long" if dr["direction"] == "bullish" else "short",
                "anchorTime": dr.get("anchorTime")
            }
            is_premium = current_price >= dr["equilibrium"]
            span = dr["swingHigh"] - dr["swingLow"]
            pct = round(((current_price - dr["swingLow"]) / span) * 100.0, 1) if span > 0 else 50.0
            pd_dict = {
                "equilibrium": dr["equilibrium"],
                "currentZone": "PREMIUM" if is_premium else "DISCOUNT",
                "rangeHigh": dr["swingHigh"],
                "rangeLow": dr["swingLow"],
                "percentage": pct,
                "anchorTime": dr.get("anchorTime")
            }

        # Live ICT Kill Zone status (UTC institutional session windows)
        # Anchored strictly to candle bar timestamp to support historical analysis and backtesting
        if len(current_df) > 0 and isinstance(current_df.index[-1], (pd.Timestamp, datetime.datetime)):
            ref_dt = current_df.index[-1]
            if getattr(ref_dt, "tzinfo", None) is None:
                ref_dt = ref_dt.tz_localize("UTC")
            else:
                ref_dt = ref_dt.tz_convert("UTC")
            mins_utc = ref_dt.hour * 60 + ref_dt.minute
        else:
            now_utc = datetime.datetime.now(datetime.timezone.utc)
            mins_utc = now_utc.hour * 60 + now_utc.minute
        kz_windows = [
            ("Asian Kill Zone", 0, 240),        # 00:00 - 04:00 UTC
            ("London Open", 420, 600),          # 07:00 - 10:00 UTC
            ("NY Open", 720, 900),              # 12:00 - 15:00 UTC
            ("London Close", 900, 1020),        # 15:00 - 17:00 UTC
        ]
        active_kz = [name for name, start_m, end_m in kz_windows if start_m <= mins_utc < end_m]
        kz_dict = {
            "isKillZone": len(active_kz) > 0,
            "currentSession": active_kz[-1] if active_kz else "Off-Session",
            "activeZones": active_kz
        }

        # Market Structure Shifts (CHoCH priority, fallback to latest BOS)
        struct_events = current_res.get("structure", {}).get("events", [])
        choch_events = [e for e in struct_events if e.get("type") == "CHoCH"]
        last_shift = choch_events[-1] if choch_events else (struct_events[-1] if struct_events else None)
        mss_dict = {
            "shifts": choch_events[-5:],
            "lastShift": last_shift,
            "currentTrend": current_res.get("structure", {}).get("trend", "neutral")
        }

        # D. Malaysian Support & Resistance (MSNR) Key Levels Summary
        current_msnr = current_res.get("msnrLevels", [])
        all_active_msnr = [m for m in (current_msnr + mtf_msnr) if not m.get("broken", False)]

        fresh_count = sum(1 for m in current_msnr if m["status"] == "FRESH" and not m.get("broken", False))
        tested_count = sum(1 for m in current_msnr if m["status"] == "TESTED" and not m.get("broken", False))
        rbs_count = sum(1 for m in current_msnr if m["type"] == "RBS" and not m.get("broken", False))
        sbr_count = sum(1 for m in current_msnr if m["type"] == "SBR" and not m.get("broken", False))
        qml_count = sum(1 for m in current_msnr if m["type"] == "QML" and not m.get("broken", False))

        def is_resistance_lvl(m: Dict[str, Any]) -> bool:
            if m.get("direction") == "bearish":
                return True
            if m.get("direction") == "bullish":
                return False
            return m.get("type") in ("A_RESISTANCE", "SBR")

        def is_support_lvl(m: Dict[str, Any]) -> bool:
            if m.get("direction") == "bullish":
                return True
            if m.get("direction") == "bearish":
                return False
            return m.get("type") in ("V_SUPPORT", "RBS")

        fresh_res = [m for m in all_active_msnr if m["price"] >= current_price and is_resistance_lvl(m) and m["status"] == "FRESH"]
        unbroken_res = [m for m in all_active_msnr if m["price"] >= current_price and is_resistance_lvl(m)]
        res_candidates = fresh_res if fresh_res else unbroken_res
        nearest_res = min(res_candidates, key=lambda m: m["price"] - current_price) if res_candidates else None

        fresh_sup = [m for m in all_active_msnr if m["price"] <= current_price and is_support_lvl(m) and m["status"] == "FRESH"]
        unbroken_sup = [m for m in all_active_msnr if m["price"] <= current_price and is_support_lvl(m)]
        sup_candidates = fresh_sup if fresh_sup else unbroken_sup
        nearest_sup = min(sup_candidates, key=lambda m: current_price - m["price"]) if sup_candidates else None

        msnr_summary = {
            "freshCount": fresh_count,
            "testedCount": tested_count,
            "rbsCount": rbs_count,
            "sbrCount": sbr_count,
            "qmlCount": qml_count,
            "nearestResistance": nearest_res,
            "nearestSupport": nearest_sup,
            "keyLevels": current_msnr,
            "mtfKeyLevels": mtf_msnr
        }

        # E. Standard Deviation (Statistical Bands + AOX/ICT Manipulation-Leg SD)
        sd_bands = compute_rolling_stddev_bands(current_df, period=20)
        manip_sd = enrich_manipulation_sd(
            current_res.get("manipulationSD"),
            current_price,
            fvgs=current_res["fvg"] + mtf_fvg,
            obs=current_res["orderBlocks"] + mtf_order_blocks,
            breakers=current_res["breakerBlocks"] + mtf_breaker_blocks,
            liquidity=current_res["liquidityPools"] + mtf_liquidity,
            msnr_levels=all_active_msnr,
        )

        # F. Top-Down Execution Model: 4H context -> 5M execution.
        # The selected chart timeframe remains responsible for chart visuals and
        # general analysis. When both dedicated feeds are supplied, execution is
        # evaluated independently on completed 5M candles inside active 4H POIs.
        execution_tf = current_tf
        execution_df = current_df
        execution_res = current_res
        execution_price = current_price
        execution_pd = pd_dict
        execution_obs = mtf_order_blocks
        execution_breakers = mtf_breaker_blocks
        execution_fvgs = mtf_fvg
        execution_liquidity = current_res["liquidityPools"] + mtf_liquidity
        execution_msnr = all_active_msnr
        execution_manip_sd = manip_sd
        execution_trend = current_res.get("structure", {}).get("trend", "neutral")

        tf_candles = candles_by_tf or {}
        candles_4h = tf_candles.get("4h") or tf_candles.get("4H") or []
        candles_5m = tf_candles.get("5m") or tf_candles.get("5M") or []
        if candles_4h and candles_5m:
            htf_df = candles_to_df(candles_4h)
            ltf_df = candles_to_df(candles_5m)
            if len(htf_df) >= 20 and len(ltf_df) >= 20:
                htf_res = self.analyze_tf(htf_df, "4h")
                ltf_res = self.analyze_tf(ltf_df, "5m")
                if len(ltf_df) > 0 and len(htf_df) > 0:
                    execution_tf = "5m"
                    execution_df = ltf_df
                    execution_res = ltf_res
                    execution_price = float(ltf_df["close"].iloc[-1])

                    # Use the 4H dealing range for premium/discount filtering.
                    htf_dr = htf_res.get("dealingRange")
                    if htf_dr and htf_dr.get("swingHigh", 0) > htf_dr.get("swingLow", 0):
                        htf_span = htf_dr["swingHigh"] - htf_dr["swingLow"]
                        htf_pct = ((execution_price - htf_dr["swingLow"]) / htf_span) * 100.0
                        execution_pd = {
                            "equilibrium": htf_dr["equilibrium"],
                            "currentZone": "PREMIUM" if execution_price >= htf_dr["equilibrium"] else "DISCOUNT",
                            "rangeHigh": htf_dr["swingHigh"],
                            "rangeLow": htf_dr["swingLow"],
                            "percentage": round(htf_pct, 1),
                            "anchorTime": htf_dr.get("anchorTime"),
                        }

                    # Restrict POI candidates to 4H and higher. Lower timeframe
                    # zones must not become their own higher-timeframe context.
                    htf_only = lambda item: tf_weights.get(str(item.get("tf", "")).lower(), 0) > tf_weights["4h"]
                    # Include the dedicated 4H analysis explicitly. The generic MTF
                    # loop may omit it when 4H is the selected chart timeframe.
                    htf_obs = [dict(item, isHTF=True) for item in htf_res["orderBlocks"]]
                    htf_breakers = [dict(item, isHTF=True) for item in htf_res["breakerBlocks"]]
                    htf_fvgs = [dict(item, isHTF=True) for item in htf_res["fvg"]]
                    htf_liquidity = [dict(item, isHTF=True) for item in htf_res["liquidityPools"]]
                    htf_msnr = [dict(item, isHTF=True) for item in htf_res["msnrLevels"]]
                    execution_obs = htf_obs + [item for item in mtf_order_blocks if htf_only(item)]
                    execution_breakers = htf_breakers + [item for item in mtf_breaker_blocks if htf_only(item)]
                    execution_fvgs = htf_fvgs + [item for item in mtf_fvg if htf_only(item)]
                    execution_liquidity = htf_liquidity + [item for item in mtf_liquidity if htf_only(item)]
                    execution_msnr = htf_msnr + [item for item in all_active_msnr if htf_only(item)]
                    execution_trend = htf_res.get("structure", {}).get("trend", "neutral")

        atr_s = self.engine.compute_atr(execution_df).ffill()
        curr_atr = float(atr_s.iloc[-1]) if len(atr_s) > 0 and not np.isnan(atr_s.iloc[-1]) else 0.0
        execution_plan = self.reversal_engine.generate_signal(
            current_tf=execution_tf,
            current_price=execution_price,
            current_df=execution_df,
            curr_atr=curr_atr,
            current_res=execution_res,
            mtf_obs=execution_obs,
            mtf_breakers=execution_breakers,
            mtf_fvgs=execution_fvgs,
            all_liquidity=execution_liquidity,
            all_msnr=execution_msnr,
            pd_dict=execution_pd,
            kz_dict=kz_dict,
            manip_sd=execution_manip_sd,
            trend=execution_trend,
        )
        if execution_tf == "5m" and execution_plan is not None:
            execution_plan["executionTimeframe"] = "5m"
            execution_plan["contextTimeframe"] = "4h"
            execution_plan["setupTimeframe"] = "15m"
            setup_candles = tf_candles.get("15m") or tf_candles.get("15M") or []
            setup_confirmed = False
            if setup_candles:
                setup_df = candles_to_df(setup_candles)
                if len(setup_df) >= 10:
                    setup_res = self.analyze_tf(setup_df, "15m")
                    wanted_direction = "bullish" if execution_plan.get("setupType") == "LONG" else "bearish"
                    setup_events = setup_res.get("structure", {}).get("events", [])
                    setup_confirmed = _has_recent_directional_choch(
                        setup_events, wanted_direction, len(setup_df) - 1, max_age_bars=4
                    )
            if not setup_confirmed:
                execution_plan["status"] = "WAITING_SETUP_CONFIRM"
                execution_plan["ltfTrigger"] = "Await 15m CHoCH at 4H POI, then 5m FVG retest"
                execution_plan["rationale"] = "4H POI context is active; waiting for a recent direction-aligned 15M CHoCH before accepting a 5M FVG retest entry."
                execution_plan.pop("entryPrice", None)
                execution_plan.pop("stopLoss", None)
                execution_plan.pop("takeProfit", None)
                execution_plan.pop("riskReward", None)
            else:
                execution_plan["rationale"] = f"4H context -> 15M setup -> 5M entry. {execution_plan.get('rationale', '')}"

        # Evaluate the three engines independently. The legacy reversal plan remains
        # untouched for dashboard compatibility; continuation/scalp are separate candidates.
        strategy_signals = []
        reversal_signal = StrategySignal.from_execution_plan(execution_plan, strategy="reversal")
        if reversal_signal:
            strategy_signals.append(reversal_signal)

        continuation_plan = None
        candles_1h = tf_candles.get("1h") or tf_candles.get("1H") or []
        candles_15m = tf_candles.get("15m") or tf_candles.get("15M") or []
        if candles_5m:
            cont_df = candles_to_df(candles_5m)
            if len(cont_df) >= 20:
                cont_res = self.analyze_tf(cont_df, "5m")
                atr_series = self.engine.compute_atr(cont_df).ffill()
                cont_atr = float(atr_series.iloc[-1]) if len(atr_series) and not np.isnan(atr_series.iloc[-1]) else 0.0
                cont_fvgs, cont_obs = [], []
                for zone_candles, zone_tf in ((candles_15m, "15m"), (candles_1h, "1h")):
                    if zone_candles:
                        zone_df = candles_to_df(zone_candles)
                        if len(zone_df) >= 10:
                            zone_res = self.analyze_tf(zone_df, zone_tf)
                            cont_fvgs.extend([dict(z, tf=zone_tf) for z in zone_res.get("fvg", [])])
                            cont_obs.extend([dict(z, tf=zone_tf) for z in zone_res.get("orderBlocks", [])])
                blocking_pois = [
                    p for p in (mtf_order_blocks + mtf_fvg)
                    if not p.get("broken", False) and not p.get("mitigated", False)
                ]
                continuation_plan = ContinuationStrategyEngine().generate_signal(
                    current_tf="5m", current_price=float(cont_df["close"].iloc[-1]),
                    current_df=cont_df, current_res=cont_res,
                    mtf_obs=cont_obs, mtf_fvgs=cont_fvgs, curr_atr=cont_atr,
                    blocking_pois=blocking_pois,
                )
                cont_signal = StrategySignal.from_execution_plan(continuation_plan, strategy="continuation")
                if cont_signal:
                    strategy_signals.append(cont_signal)

        scalp_plan = None
        candles_3m = tf_candles.get("3m") or tf_candles.get("3M") or []
        candles_1m = tf_candles.get("1m") or tf_candles.get("1M") or []
        if candles_5m and candles_3m and candles_1m:
            context_df, setup_df, scalp_df = map(candles_to_df, (candles_5m, candles_3m, candles_1m))
            if len(context_df) >= 10 and len(setup_df) >= 10 and len(scalp_df) >= 10:
                context_res = self.analyze_tf(context_df, "5m")
                setup_res = self.analyze_tf(setup_df, "3m")
                scalp_res = self.analyze_tf(scalp_df, "1m")
                scalp_atr_series = self.engine.compute_atr(scalp_df).ffill()
                scalp_atr = float(scalp_atr_series.iloc[-1]) if len(scalp_atr_series) and not np.isnan(scalp_atr_series.iloc[-1]) else 0.0
                blocking_pois = [
                    p for p in (mtf_order_blocks + mtf_fvg)
                    if not p.get("broken", False) and not p.get("mitigated", False)
                ]
                scalp_plan = ScalpingStrategyEngine().generate_signal(
                    context_5m=context_res, setup_3m=setup_res,
                    execution_1m_df=scalp_df, execution_1m=scalp_res,
                    current_price=float(scalp_df["close"].iloc[-1]), curr_atr=scalp_atr,
                    blocking_pois=blocking_pois,
                )
                scalp_signal = StrategySignal.from_execution_plan(scalp_plan, strategy="scalping")
                if scalp_signal:
                    strategy_signals.append(scalp_signal)

        # G. Institutional Daily Narrative (PDH, PDL, Midnight Open, Asian Range & SD)
        narrative_obj = DailyNarrativeEngine.compute_narrative(current_df)
        narrative_dict = None
        if narrative_obj:
            narrative_dict = {
                "pdh": narrative_obj.pdh,
                "pdl": narrative_obj.pdl,
                "pdClose": narrative_obj.pd_close,
                "pwh": narrative_obj.pwh,
                "pwl": narrative_obj.pwl,
                "midnightOpen": narrative_obj.midnight_open,
                "ny830Open": narrative_obj.ny_830_open,
                "asianHigh": narrative_obj.asian_high,
                "asianLow": narrative_obj.asian_low,
                "asianEq": narrative_obj.asian_eq,
                "asianSD": narrative_obj.asian_sd_levels,
                "cbdrHigh": narrative_obj.cbdr_high,
                "cbdrLow": narrative_obj.cbdr_low,
                "drawOnLiquidity": narrative_obj.draw_on_liquidity
            }

        # H. Pro-Trader Situational Brain (15m+ Fresh MSNR + Midnight/OTE Fib Confluences)
        pro_eval = self.pro_brain.evaluate(
            current_tf=execution_tf,
            current_df=execution_df,
            current_res=execution_res,
            curr_atr=curr_atr,
            all_obs=current_res.get("orderBlocks", []) + mtf_order_blocks,
            all_fvgs=current_res.get("fvg", []) + mtf_fvg,
            all_liquidity=current_res["liquidityPools"] + mtf_liquidity,
            all_msnr=all_active_msnr,
            narrative=narrative_dict,
            kz_dict=kz_dict,
        )
        existing_strategies = {
            (s.strategy, str((s.metadata or {}).get("playbook") or ""))
            for s in strategy_signals
            if s.status.startswith("TRIGGERED")
        }
        for cand in pro_eval.get("candidates", []):
            cand_strat = str(cand.get("strategy", "reversal"))
            cand_pb = str(cand.get("playbook") or "")
            if (cand_strat, cand_pb) not in existing_strategies:
                cand_signal = StrategySignal.from_execution_plan(cand, strategy=cand_strat)
                if cand_signal:
                    strategy_signals.append(cand_signal)
                    existing_strategies.add((cand_strat, cand_pb))

        if (execution_plan is None or not str(execution_plan.get("status", "")).startswith("TRIGGERED")) and pro_eval.get("bestPlan"):
            execution_plan = pro_eval["bestPlan"]

        opportunity_candidates = OpportunityRiskManager().aggregate(strategy_signals)

        # Attach learned winProbability to executionPlan and strategySignals
        def _safe_rr_float(val: Any) -> float:
            if isinstance(val, (int, float)):
                return float(val)
            if isinstance(val, str):
                try:
                    return float(val.upper().replace("R", "").strip())
                except ValueError:
                    return 2.0
            return 2.0

        hour_utc = int(pd.Timestamp(current_df.index[-1]).hour) if len(current_df) > 0 else 12
        if execution_plan and execution_plan.get("entryPrice") and execution_plan.get("stopLoss"):
            execution_plan["winProbability"] = self.trade_scorer.predict_win_probability(
                _safe_rr_float(execution_plan.get("riskReward")),
                float(execution_plan["entryPrice"]),
                float(execution_plan["stopLoss"]),
                str(execution_plan.get("setupType", "BUY")),
                hour_utc,
            )

        serialized_signals = []
        for signal in strategy_signals:
            s_dict = signal.to_dict()
            if s_dict.get("entryPrice") and s_dict.get("stopLoss"):
                s_dict["winProbability"] = self.trade_scorer.predict_win_probability(
                    _safe_rr_float(s_dict.get("riskReward")),
                    float(s_dict["entryPrice"]),
                    float(s_dict["stopLoss"]),
                    str(s_dict.get("direction", "BUY")),
                    hour_utc,
                )
            serialized_signals.append(s_dict)

        return {
            "status": "ok",
            "engine": "python_ict_smc",
            "proTraderContext": pro_eval.get("context"),
            "currentTF": current_tf,
            "currentPrice": current_price,
            "structure": current_res["structure"],
            "smc": {
                "orderBlocks": current_res["orderBlocks"],
                "breakerBlocks": current_res["breakerBlocks"],
                "fvg": current_res["fvg"],
                "liquidityPools": current_res["liquidityPools"],
                "mtf": {
                    "orderBlocks": mtf_order_blocks,
                    "breakerBlocks": mtf_breaker_blocks,
                    "fvg": mtf_fvg,
                    "liquidityPools": mtf_liquidity
                }
            },
            "ict": {
                "ote": ote_dict,
                "premiumDiscount": pd_dict,
                "killZones": kz_dict,
                "mss": mss_dict
            },
            "stdDev": {
                "bands": sd_bands,
                "manipulation": manip_sd
            },
            "msnr": msnr_summary,
            "dailyNarrative": narrative_dict,
            "executionPlan": execution_plan,
            "strategySignals": serialized_signals,
            "opportunityCandidates": opportunity_candidates,
            "strategyEngineStatus": {
                "reversal": "evaluated",
                "continuation": "evaluated" if candles_5m else "waiting_for_5m_data",
                "scalping": "evaluated" if (candles_5m and candles_3m and candles_1m) else "waiting_for_5m_3m_1m_data"
            }
        }

