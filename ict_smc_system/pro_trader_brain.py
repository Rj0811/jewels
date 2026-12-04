"""Pro-Trader Situational Decision Brain.

Thinks like an experienced discretionary ICT / SMC / MSNR trader:
Instead of forcing every rule from every strategy to pass at the same time,
it first reads the live Market Context (Midnight Open, Midnight/OTE Fibs,
PDH/PDL, Asian Range, MSNR Fresh Levels, HTF POIs, and ATR regime), then
selects and evaluates ONLY the playbook(s) suited to the current situation:

1. PO3_MIDNIGHT_REVERSAL:
   Power-of-3 Judas Swing beyond Midnight Open / Asian High-Low / PDH-PDL
   into Premium/Discount or OTE Fib (0.618-0.786), confirmed by LTF CHoCH/MSS.
2. TREND_OTE_CONTINUATION:
   Directional trend with BOS pulling back into OTE Fib (0.618-0.786),
   FVG/OB, or flipped MSNR (RBS/SBR) with directional continuation close.
3. MSNR_QML_REACTION:
   Price tapping an untouched FRESH MSNR level (A/V-shape, QML, RBS, SBR)
   with strong wick rejection / engulfing close and clean structural room.
4. KEY_LEVEL_SCALP:
   Tactical reaction at a 15m/1h POI or MSNR zone with LTF micro-shift or
   rejection engulfing and >= 1.5R room to the nearest opposing zone.
"""
from typing import Any, Dict, List, Optional
import pandas as pd


class ProTraderBrain:
    """Situational multi-playbook trade detector for ICT / SMC / MSNR."""

    @staticmethod
    def _sec(value: Any) -> int:
        try:
            if isinstance(value, (int, float)):
                return int(value)
            return int(pd.Timestamp(value).timestamp())
        except (TypeError, ValueError, OverflowError):
            return 0

    @staticmethod
    def compute_midnight_fibs(
        df: pd.DataFrame,
        narrative: Optional[Dict[str, Any]],
        current_price: float,
    ) -> Optional[Dict[str, Any]]:
        """Compute Midnight-Open / Intraday Range Fibs (EQ 50% & OTE 61.8%-78.6%)."""
        if df is None or len(df) < 5 or current_price <= 0:
            return None

        midnight_open = (narrative or {}).get("midnightOpen")
        asian_high = (narrative or {}).get("asianHigh")
        asian_low = (narrative or {}).get("asianLow")

        # Anchor intraday range from recent session swing high/low
        recent = df.tail(min(len(df), 96))
        swing_high = float(recent["high"].max())
        swing_low = float(recent["low"].min())
        if swing_high <= swing_low:
            return None

        span = swing_high - swing_low
        bull_ote_low = swing_high - 0.786 * span
        bull_ote_high = swing_high - 0.618 * span
        bear_ote_low = swing_low + 0.618 * span
        bear_ote_high = swing_low + 0.786 * span
        eq = (swing_high + swing_low) / 2.0

        po3_bias = "NEUTRAL"
        if midnight_open is not None:
            m_open = float(midnight_open)
            if current_price < m_open:
                po3_bias = "DISCOUNT_BELOW_MIDNIGHT"  # Manipulation below Midnight Open -> favor longs
            elif current_price > m_open:
                po3_bias = "PREMIUM_ABOVE_MIDNIGHT"   # Manipulation above Midnight Open -> favor shorts

        swept_asian_high = bool(asian_high is not None and swing_high >= float(asian_high) and current_price < float(asian_high))
        swept_asian_low = bool(asian_low is not None and swing_low <= float(asian_low) and current_price > float(asian_low))

        return {
            "midnightOpen": float(midnight_open) if midnight_open is not None else None,
            "po3Bias": po3_bias,
            "swingHigh": round(swing_high, 4),
            "swingLow": round(swing_low, 4),
            "equilibrium": round(eq, 4),
            "bullishOteZone": [round(bull_ote_low, 4), round(bull_ote_high, 4)],
            "bearishOteZone": [round(bear_ote_low, 4), round(bear_ote_high, 4)],
            "inBullishOte": bull_ote_low <= current_price <= bull_ote_high,
            "inBearishOte": bear_ote_low <= current_price <= bear_ote_high,
            "sweptAsianHigh": swept_asian_high,
            "sweptAsianLow": swept_asian_low,
        }

    @staticmethod
    def _nearest_target(
        is_long: bool,
        entry: float,
        risk: float,
        min_rr: float,
        max_rr: float,
        liquidity_pools: List[Dict[str, Any]],
        msnr_levels: List[Dict[str, Any]],
        fvgs: List[Dict[str, Any]],
        narrative: Optional[Dict[str, Any]],
    ) -> Optional[float]:
        """Find nearest valid structural target within [min_rr, max_rr]."""
        if risk <= 0:
            return None
        min_dist = risk * min_rr
        max_dist = risk * max_rr
        cands: List[float] = []

        if is_long:
            for p in liquidity_pools:
                if not p.get("swept") and p.get("type") == "buy_side":
                    price = float(p.get("price", 0))
                    if entry + min_dist <= price <= entry + max_dist:
                        cands.append(price)
            for m in msnr_levels:
                if not m.get("broken") and m.get("type") in ("A_RESISTANCE", "SBR", "QML"):
                    price = float(m.get("price", 0))
                    if entry + min_dist <= price <= entry + max_dist:
                        cands.append(price)
            for f in fvgs:
                if f.get("type") == "bearish" and not f.get("mitigated"):
                    price = float(f.get("low", 0))
                    if entry + min_dist <= price <= entry + max_dist:
                        cands.append(price)
            for key in ("midnightOpen", "asianHigh", "asianEq", "pdh"):
                val = (narrative or {}).get(key)
                if val is not None:
                    price = float(val)
                    if entry + min_dist <= price <= entry + max_dist:
                        cands.append(price)
            return float(min(cands)) if cands else None
        else:
            for p in liquidity_pools:
                if not p.get("swept") and p.get("type") == "sell_side":
                    price = float(p.get("price", 0))
                    if entry - max_dist <= price <= entry - min_dist:
                        cands.append(price)
            for m in msnr_levels:
                if not m.get("broken") and m.get("type") in ("V_SUPPORT", "RBS", "QML"):
                    price = float(m.get("price", 0))
                    if entry - max_dist <= price <= entry - min_dist:
                        cands.append(price)
            for f in fvgs:
                if f.get("type") == "bullish" and not f.get("mitigated"):
                    price = float(f.get("high", 0))
                    if entry - max_dist <= price <= entry - min_dist:
                        cands.append(price)
            for key in ("midnightOpen", "asianLow", "asianEq", "pdl"):
                val = (narrative or {}).get(key)
                if val is not None:
                    price = float(val)
                    if entry - max_dist <= price <= entry - min_dist:
                        cands.append(price)
            return float(max(cands)) if cands else None

    @staticmethod
    def _candle_rejection(df: pd.DataFrame, is_long: bool) -> bool:
        """True when the latest completed candle shows clean directional rejection or engulfing."""
        if df is None or len(df) < 2:
            return False
        curr = df.iloc[-1]
        prev = df.iloc[-2]
        o, h, l, c = float(curr["open"]), float(curr["high"]), float(curr["low"]), float(curr["close"])
        po, pc = float(prev["open"]), float(prev["close"])
        rng = max(h - l, 1e-9)
        body = abs(c - o)
        lower_wick = min(o, c) - l
        upper_wick = h - max(o, c)

        if is_long:
            bullish_close = c > o and (body / rng >= 0.40 or lower_wick / rng >= 0.40)
            engulfing = c > o and c >= max(po, pc)
            return bullish_close or engulfing
        else:
            bearish_close = c < o and (body / rng >= 0.40 or upper_wick / rng >= 0.40)
            engulfing = c < o and c <= min(po, pc)
            return bearish_close or engulfing

    def evaluate(
        self,
        current_tf: str,
        current_df: pd.DataFrame,
        current_res: Dict[str, Any],
        curr_atr: float,
        all_obs: List[Dict[str, Any]],
        all_fvgs: List[Dict[str, Any]],
        all_liquidity: List[Dict[str, Any]],
        all_msnr: List[Dict[str, Any]],
        narrative: Optional[Dict[str, Any]] = None,
        kz_dict: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Evaluate situational playbooks and return context + best setup (if any)."""
        if current_df is None or len(current_df) < 5:
            return {"context": {"activePlaybook": "NONE"}, "candidates": [], "bestPlan": None}

        current_price = float(current_df["close"].iloc[-1])
        curr_atr = max(float(curr_atr), current_price * 0.0005)
        n = len(current_df)
        latest_ts = self._sec(current_df.index[-1])
        midnight_fibs = self.compute_midnight_fibs(current_df, narrative, current_price)
        struct = (current_res or {}).get("structure", {})
        events = struct.get("events", [])
        trend = str(struct.get("trend", "neutral")).lower()
        kz_session = (kz_dict or {}).get("currentSession", "Off-Session")

        candidates: List[Dict[str, Any]] = []
        recent_low = float(current_df["low"].tail(6).min())
        recent_high = float(current_df["high"].tail(6).max())

        # ── PLAYBOOK 1: PO3 / MIDNIGHT OPEN + OTE FIB REVERSAL ──
        if midnight_fibs:
            for is_long in (True, False):
                direction = "bullish" if is_long else "bearish"
                po3_aligned = (
                    (is_long and (midnight_fibs["po3Bias"] == "DISCOUNT_BELOW_MIDNIGHT" or midnight_fibs["sweptAsianLow"] or midnight_fibs["inBullishOte"]))
                    or ((not is_long) and (midnight_fibs["po3Bias"] == "PREMIUM_ABOVE_MIDNIGHT" or midnight_fibs["sweptAsianHigh"] or midnight_fibs["inBearishOte"]))
                )
                recent_shift = [
                    e for e in events
                    if e.get("direction") == direction
                    and e.get("type") in ("CHoCH", "BOS")
                    and (n - 1 - int(e.get("index", 0))) <= 12
                ]
                if po3_aligned and recent_shift and self._candle_rejection(current_df, is_long):
                    pad = max(curr_atr * 0.25, current_price * 0.00015)
                    sl = (recent_low - pad) if is_long else (recent_high + pad)
                    risk = abs(current_price - sl)
                    tp = self._nearest_target(is_long, current_price, risk, 1.8, 4.0, all_liquidity, all_msnr, all_fvgs, narrative)
                    if tp is not None and risk > 0:
                        rr = round(abs(tp - current_price) / risk, 2)
                        confluences = ["PO3 Midnight Fibs"]
                        if midnight_fibs["inBullishOte"] or midnight_fibs["inBearishOte"]:
                            confluences.append("OTE Fib 61.8-78.6%")
                        if midnight_fibs["sweptAsianHigh"] or midnight_fibs["sweptAsianLow"]:
                            confluences.append("Asian Sweep")
                        confluences.append(f"{current_tf.upper()} {recent_shift[-1]['type']}")
                        candidates.append({
                            "playbook": "PO3_MIDNIGHT_REVERSAL",
                            "strategy": "reversal",
                            "setupType": "LONG" if is_long else "SHORT",
                            "status": "TRIGGERED_PO3_REVERSAL",
                            "entryPrice": round(current_price, 4),
                            "stopLoss": round(sl, 4),
                            "takeProfit": round(tp, 4),
                            "riskReward": f"{rr:.2f} R",
                            "tf": current_tf,
                            "executionTimeframe": current_tf,
                            "triggerTime": latest_ts,
                            "timestamp": latest_ts,
                            "ltfTrigger": f"PO3 Midnight Sweep + {recent_shift[-1]['type']}",
                            "htfZone": "Midnight Open / OTE Fib",
                            "confluences": confluences,
                            "rationale": f"Power-of-3 manipulation relative to Midnight Open with OTE Fib & {current_tf.upper()} {recent_shift[-1]['type']} confirmation.",
                            "priorityScore": 90,
                        })

        # ── PLAYBOOK 2: TREND BOS + OTE FIB / RBS-SBR CONTINUATION ──
        if trend in ("bullish", "bearish"):
            is_long = trend == "bullish"
            recent_bos = [
                e for e in events
                if e.get("type") == "BOS" and e.get("direction") == trend
                and (n - 1 - int(e.get("index", 0))) <= 18
            ]
            # Check pullback into active FVG/OB, RBS/SBR, or OTE Fib
            in_ote = bool(midnight_fibs and (midnight_fibs["inBullishOte"] if is_long else midnight_fibs["inBearishOte"]))
            active_zones = [
                z for z in (all_fvgs + all_obs)
                if z.get("type") == trend and not z.get("broken") and not z.get("mitigated")
                and float(z.get("low", 0)) - curr_atr * 0.2 <= current_price <= float(z.get("high", 0)) + curr_atr * 0.2
            ]
            flipped_msnr = [
                m for m in all_msnr
                if not m.get("broken")
                and m.get("type") == ("RBS" if is_long else "SBR")
                and abs(current_price - float(m.get("price", 0))) <= curr_atr * 0.6
            ]
            if recent_bos and (in_ote or active_zones or flipped_msnr) and self._candle_rejection(current_df, is_long):
                pad = max(curr_atr * 0.25, current_price * 0.00015)
                if active_zones:
                    z = active_zones[-1]
                    sl = (float(z["low"]) - pad) if is_long else (float(z["high"]) + pad)
                else:
                    sl = (recent_low - pad) if is_long else (recent_high + pad)
                risk = abs(current_price - sl)
                tp = self._nearest_target(is_long, current_price, risk, 1.8, 4.0, all_liquidity, all_msnr, all_fvgs, narrative)
                if tp is not None and risk > 0:
                    rr = round(abs(tp - current_price) / risk, 2)
                    confluences = [f"{trend.title()} BOS"]
                    if in_ote:
                        confluences.append("OTE Fib 61.8-78.6%")
                    if flipped_msnr:
                        confluences.append(flipped_msnr[-1]["type"])
                    if active_zones:
                        confluences.append("FVG/OB Pullback")
                    candidates.append({
                        "playbook": "TREND_OTE_CONTINUATION",
                        "strategy": "continuation",
                        "setupType": "LONG" if is_long else "SHORT",
                        "status": "TRIGGERED_CONTINUATION",
                        "entryPrice": round(current_price, 4),
                        "stopLoss": round(sl, 4),
                        "takeProfit": round(tp, 4),
                        "riskReward": f"{rr:.2f} R",
                        "tf": current_tf,
                        "executionTimeframe": current_tf,
                        "triggerTime": latest_ts,
                        "timestamp": latest_ts,
                        "ltfTrigger": f"{trend.title()} BOS + Pullback Rejection",
                        "htfZone": "OTE / Flipped MSNR" if flipped_msnr else "Trend BOS Pullback",
                        "confluences": confluences,
                        "rationale": f"With-trend {trend} BOS pullback into {'OTE/RBS-SBR' if (in_ote or flipped_msnr) else 'FVG/OB'} with rejection close.",
                        "priorityScore": 85,
                    })

        # ── PLAYBOOK 3: FRESH MSNR / QML KEY-LEVEL REACTION ──
        for lvl in all_msnr:
            if lvl.get("broken") or lvl.get("status") != "FRESH":
                continue
            lvl_price = float(lvl.get("price", 0))
            wick_price = float(lvl.get("wickPrice", lvl_price))
            lvl_type = str(lvl.get("type", ""))
            is_sup = lvl.get("direction") == "bullish" or lvl_type in ("V_SUPPORT", "RBS")
            is_res = lvl.get("direction") == "bearish" or lvl_type in ("A_RESISTANCE", "SBR")
            if not (is_sup or is_res):
                continue
            is_long = is_sup
            zone_lo = min(lvl_price, wick_price) - curr_atr * 0.25
            zone_hi = max(lvl_price, wick_price) + curr_atr * 0.25
            tapped = float(current_df["low"].tail(3).min()) <= zone_hi and float(current_df["high"].tail(3).max()) >= zone_lo
            if not tapped or not self._candle_rejection(current_df, is_long):
                continue
            pad = max(curr_atr * 0.2, current_price * 0.00015)
            sl = (min(lvl_price, wick_price, recent_low) - pad) if is_long else (max(lvl_price, wick_price, recent_high) + pad)
            risk = abs(current_price - sl)
            tp = self._nearest_target(is_long, current_price, risk, 1.8, 3.5, all_liquidity, all_msnr, all_fvgs, narrative)
            if tp is not None and risk > 0:
                rr = round(abs(tp - current_price) / risk, 2)
                candidates.append({
                    "playbook": "MSNR_QML_REACTION",
                    "strategy": "reversal",
                    "setupType": "LONG" if is_long else "SHORT",
                    "status": "TRIGGERED_MSNR",
                    "entryPrice": round(current_price, 4),
                    "stopLoss": round(sl, 4),
                    "takeProfit": round(tp, 4),
                    "riskReward": f"{rr:.2f} R",
                    "tf": current_tf,
                    "executionTimeframe": current_tf,
                    "triggerTime": latest_ts,
                    "timestamp": latest_ts,
                    "ltfTrigger": f"Fresh {lvl.get('tf', '')} {lvl_type} Rejection",
                    "htfZone": f"FRESH {lvl_type} ({lvl_price:.2f})",
                    "confluences": [f"FRESH {lvl_type}", f"{lvl.get('tf', current_tf)} Key Level", "Rejection Candle"],
                    "rationale": f"Untapped FRESH MSNR {lvl_type} at {lvl_price:.2f} rejected cleanly with {rr:.2f}R room to opposing liquidity.",
                    "priorityScore": 80,
                })
                break

        # ── PLAYBOOK 4: KEY-LEVEL TACTICAL SCALP (1.5R+ Reaction off 15m/1h POI) ──
        htf_pois = [
            z for z in (all_obs + all_fvgs)
            if not z.get("broken") and not z.get("mitigated")
            and str(z.get("tf", "")).lower() in ("15m", "30m", "1h", "4h")
        ]
        for z in htf_pois:
            z_type = str(z.get("type", "")).lower()
            if z_type not in ("bullish", "bearish"):
                continue
            is_long = z_type == "bullish"
            z_lo, z_hi = float(z.get("low", 0)), float(z.get("high", 0))
            tapped = float(current_df["low"].tail(3).min()) <= z_hi and float(current_df["high"].tail(3).max()) >= z_lo
            if not tapped or not self._candle_rejection(current_df, is_long):
                continue
            pad = max(curr_atr * 0.2, current_price * 0.0001)
            sl = (min(z_lo, recent_low) - pad) if is_long else (max(z_hi, recent_high) + pad)
            risk = abs(current_price - sl)
            tp = self._nearest_target(is_long, current_price, risk, 1.5, 2.8, all_liquidity, all_msnr, all_fvgs, narrative)
            if tp is not None and risk > 0:
                rr = round(abs(tp - current_price) / risk, 2)
                candidates.append({
                    "playbook": "KEY_LEVEL_SCALP",
                    "strategy": "scalping",
                    "setupType": "LONG" if is_long else "SHORT",
                    "status": "TRIGGERED_SCALP",
                    "entryPrice": round(current_price, 4),
                    "stopLoss": round(sl, 4),
                    "takeProfit": round(tp, 4),
                    "riskReward": f"{rr:.2f} R",
                    "tf": current_tf,
                    "executionTimeframe": current_tf,
                    "triggerTime": latest_ts,
                    "timestamp": latest_ts,
                    "ltfTrigger": f"{z.get('tf', '15m')} POI Reaction Scalp",
                    "htfZone": f"{z.get('tf', '15m')} {z_type.title()} POI",
                    "confluences": [f"{z.get('tf', '15m')} POI Tap", "Rejection Engulfing", f"{kz_session}"],
                    "rationale": f"Tactical {rr:.2f}R reaction scalp off {z.get('tf', '15m')} {z_type} POI toward nearest opposing liquidity.",
                    "priorityScore": 70,
                })
                break

        # Arbitrate & pick highest-conviction situational candidate
        candidates.sort(
            key=lambda c: (c.get("priorityScore", 0), float(str(c.get("riskReward", "0")).split()[0])),
            reverse=True,
        )
        best_plan = candidates[0] if candidates else None
        active_playbook = best_plan["playbook"] if best_plan else (
            "AWAIT_PO3_CONFIRM" if midnight_fibs and midnight_fibs["po3Bias"] != "NEUTRAL" else "SCANNING_CONTEXT"
        )

        return {
            "context": {
                "activePlaybook": active_playbook,
                "midnightFibs": midnight_fibs,
                "session": kz_session,
                "trend": trend,
                "candidateCount": len(candidates),
            },
            "candidates": candidates,
            "bestPlan": best_plan,
        }
