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

        # 9. Malaysian Support & Resistance (MSNR) Key Levels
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
            "msnr": msnr_summary,
            "executionPlan": None  # Intentionally disabled as requested
        }

