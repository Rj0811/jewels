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
                        "time": ts_to_sec(ob.candle_time),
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
                    "broken": False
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
                "broken": fvg_broken,
                "tf": tf_label
            })

        # 6. Formatted Structure Events (BOS / CHoCH)
        formatted_structure = []
        trend = "bullish"
        for m in mss_events:
            is_bull = m.direction == Direction.BULLISH
            ev_type = "CHoCH" if (is_bull and trend == "bearish") or (not is_bull and trend == "bullish") else "BOS"
            trend = "bullish" if is_bull else "bearish"
            formatted_structure.append({
                "type": ev_type,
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
                "status": ml.status.value,
                "time": ts_to_sec(ml.timestamp),
                "testCount": int(ml.test_count),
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

        res_types = ("A_RESISTANCE", "SBR")
        sup_types = ("V_SUPPORT", "RBS")

        fresh_res = [m for m in all_active_msnr if m["price"] >= current_price and m["type"] in res_types and m["status"] == "FRESH"]
        unbroken_res = [m for m in all_active_msnr if m["price"] >= current_price and m["type"] in res_types]
        res_candidates = fresh_res if fresh_res else unbroken_res
        nearest_res = min(res_candidates, key=lambda m: m["price"] - current_price) if res_candidates else None

        fresh_sup = [m for m in all_active_msnr if m["price"] <= current_price and m["type"] in sup_types and m["status"] == "FRESH"]
        unbroken_sup = [m for m in all_active_msnr if m["price"] <= current_price and m["type"] in sup_types]
        sup_candidates = fresh_sup if fresh_sup else unbroken_sup
        nearest_sup = min(sup_candidates, key=lambda m: current_price - m["price"]) if sup_candidates else None

        msnr_summary = {
            "freshCount": fresh_count,
            "testedCount": tested_count,
            "rbsCount": rbs_count,
            "sbrCount": sbr_count,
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

        return {
            "status": "ok",
            "engine": "python_ict_smc",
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
            "executionPlan": None  # Intentionally disabled as requested
        }

