"""Pro-Trader Situational Decision Brain.

Driven by 6-month real XAUUSD stress-test evidence:
The core positive-expectancy edge (+44.59R, 1.64 PF, 5.87R max DD after 0.10%
round-trip costs) comes from untouched 15m+ FRESH MSNR / QML / RBS / SBR
reactions with clean structural room (>= 1.8R).

Midnight Open, OTE Fibs (61.8%-78.6%), Asian High/Low sweeps, and Trend BOS
are layered as situational confluences on top of the 15m+ Fresh MSNR core
rather than firing standalone low-edge counter-trend or tight 1.5R scalps.
"""
from typing import Any, Dict, List, Optional
import pandas as pd
from .patterns import SMCPatternEngine, Direction
from .reaction_profiles import STRICT, ReactionProfile


class ProTraderBrain:
    """Situational 15m+ Fresh MSNR + ICT Confluence Engine."""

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

        if not isinstance(df.index, pd.DatetimeIndex) or df.index.tz is None:
            return None
        local = df.tz_convert("America/New_York")
        day = local.index[-1].normalize()
        session = local.loc[local.index >= day - pd.Timedelta(hours=4)]
        accumulation = session.loc[(session.index >= day - pd.Timedelta(hours=4)) & (session.index < day + pd.Timedelta(hours=2))]
        after = session.loc[session.index >= day + pd.Timedelta(hours=2)]
        # Require coverage of the configured 20:00-02:00 NY accumulation window.
        if len(accumulation) < 3 or after.empty or accumulation.index[0] > day - pd.Timedelta(hours=3, minutes=30):
            return None
        asian_high = float(accumulation.high.max())
        asian_low = float(accumulation.low.min())
        engine = SMCPatternEngine()
        swings = engine.detect_swings(session)
        events = engine.detect_mss(session, swings)
        shifts = [e for e in events if e.displaced and e.event_type == "CHoCH"]
        if not shifts:
            return None
        shift = shifts[-1]
        dr = engine.calculate_dealing_range(swings, session, [shift])
        if dr is None:
            return None
        swing_high, swing_low = dr.swing_high, dr.swing_low
        if swing_high <= swing_low:
            return None
        prior = after.loc[after.index < shift.timestamp]
        swept_asian_high = bool(((prior.high > asian_high) & (prior.close < asian_high)).any())
        swept_asian_low = bool(((prior.low < asian_low) & (prior.close > asian_low)).any())
        po3_state = "WAITING"
        if swept_asian_low and shift.direction == Direction.BULLISH and current_price > asian_low:
            po3_state = "BULLISH_DISTRIBUTION"
        elif swept_asian_high and shift.direction == Direction.BEARISH and current_price < asian_high:
            po3_state = "BEARISH_DISTRIBUTION"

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
                po3_bias = "DISCOUNT_BELOW_MIDNIGHT"
            elif current_price > m_open:
                po3_bias = "PREMIUM_ABOVE_MIDNIGHT"


        return {
            "midnightOpen": float(midnight_open) if midnight_open is not None else None,
            "po3Bias": po3_bias,
            "po3State": po3_state,
            "swingHigh": round(swing_high, 4),
            "swingLow": round(swing_low, 4),
            "equilibrium": round(eq, 4),
            "bullishOteZone": [round(bull_ote_low, 4), round(bull_ote_high, 4)],
            "bearishOteZone": [round(bear_ote_low, 4), round(bear_ote_high, 4)],
            "inBullishOte": shift.direction == Direction.BULLISH and bull_ote_low <= current_price <= bull_ote_high,
            "inBearishOte": shift.direction == Direction.BEARISH and bear_ote_low <= current_price <= bear_ote_high,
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
                    if entry < price <= entry + max_dist:
                        cands.append(price)
            for m in msnr_levels:
                if not m.get("broken") and m.get("type") in ("A_RESISTANCE", "SBR", "QML") and (m.get("type") != "QML" or m.get("direction") == "bearish"):
                    price = float(m.get("price", 0))
                    if entry < price <= entry + max_dist:
                        cands.append(price)
            for f in fvgs:
                if f.get("type") == "bearish" and not f.get("mitigated"):
                    price = float(f.get("low", 0))
                    if entry < price <= entry + max_dist:
                        cands.append(price)
            for key in ("midnightOpen", "asianHigh", "asianEq", "pdh"):
                val = (narrative or {}).get(key)
                if val is not None:
                    price = float(val)
                    if entry < price <= entry + max_dist:
                        cands.append(price)
            return float(min(cands)) if cands and min(cands) - entry >= min_dist else None
        else:
            for p in liquidity_pools:
                if not p.get("swept") and p.get("type") == "sell_side":
                    price = float(p.get("price", 0))
                    if entry - max_dist <= price < entry:
                        cands.append(price)
            for m in msnr_levels:
                if not m.get("broken") and m.get("type") in ("V_SUPPORT", "RBS", "QML") and (m.get("type") != "QML" or m.get("direction") == "bullish"):
                    price = float(m.get("price", 0))
                    if entry - max_dist <= price < entry:
                        cands.append(price)
            for f in fvgs:
                if f.get("type") == "bullish" and not f.get("mitigated"):
                    price = float(f.get("high", 0))
                    if entry - max_dist <= price < entry:
                        cands.append(price)
            for key in ("midnightOpen", "asianLow", "asianEq", "pdl"):
                val = (narrative or {}).get(key)
                if val is not None:
                    price = float(val)
                    if entry - max_dist <= price < entry:
                        cands.append(price)
            return float(max(cands)) if cands and entry - max(cands) >= min_dist else None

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
        diagnostics: Optional[Dict[str, int]] = None,
        profile: ReactionProfile = STRICT,
    ) -> Dict[str, Any]:
        """Evaluate 15m+ Fresh MSNR reactions enriched with ICT & Midnight Fib confluences."""
        if current_df is None or len(current_df) < 5:
            return {"context": {"activePlaybook": "NONE"}, "candidates": [], "bestPlan": None}

        current_price = float(current_df["close"].iloc[-1])
        curr_atr = max(float(curr_atr), current_price * 0.0005)
        latest_ts = self._sec(current_df.index[-1])
        midnight_fibs = self.compute_midnight_fibs(current_df, narrative, current_price)
        struct = (current_res or {}).get("structure", {})
        events = struct.get("events", [])
        trend = str(struct.get("trend", "neutral")).lower()
        kz_session = (kz_dict or {}).get("currentSession", "Off-Session")

        candidates: List[Dict[str, Any]] = []
        recent_low = float(current_df["low"].tail(profile.stop_bars).min())
        recent_high = float(current_df["high"].tail(profile.stop_bars).max())

        def count(key):
            if diagnostics is not None:
                diagnostics[key] = diagnostics.get(key, 0) + 1

        # Core Edge: Untouched 15m+ FRESH MSNR / QML / RBS / SBR Reaction
        for lvl in all_msnr:
            count("levels_examined")
            if lvl.get("broken") or lvl.get("status") == "BROKEN":
                count("reject_broken")
                continue
            if not (lvl.get("status") == "FRESH" or (lvl.get("testCount") == 1 and lvl.get("firstTouchTime") == latest_ts) or (profile.allow_tested and lvl.get("status") == "TESTED")):
                count("reject_freshness")
                continue
            lvl_tf = str(lvl.get("tf", "")).lower()
            if lvl_tf not in ("15m", "30m", "1h", "4h", "1d"):
                count("reject_timeframe")
                continue

            lvl_price = float(lvl.get("price", 0))
            wick_price = float(lvl.get("wickPrice", lvl_price))
            lvl_type = str(lvl.get("type", ""))
            is_sup = lvl.get("direction") == "bullish" or lvl_type in ("V_SUPPORT", "RBS")
            is_res = lvl.get("direction") == "bearish" or lvl_type in ("A_RESISTANCE", "SBR")
            if is_sup == is_res:
                count("reject_direction")
                continue

            is_long = is_sup
            zone_lo = min(lvl_price, wick_price) - curr_atr * 0.25
            zone_hi = max(lvl_price, wick_price) + curr_atr * 0.25
            reaction = current_df.tail(profile.reaction_bars)
            confirmed = self._sec(lvl.get("time", 0))
            overlaps = (reaction.low <= zone_hi) & (reaction.high >= zone_lo)
            if profile.reaction_bars > 1:
                overlaps &= pd.Series([self._sec(t) >= confirmed for t in reaction.index], index=reaction.index, dtype=bool)
            tapped = bool(overlaps.any()) and (current_price > lvl_price if is_long else current_price < lvl_price)
            if not tapped:
                count("reject_tap_reclaim")
                continue
            if not self._candle_rejection(current_df, is_long):
                count("reject_candle")
                continue

            pad = max(curr_atr * 0.2, current_price * 0.00015)
            sl = (min(lvl_price, wick_price, recent_low) - pad) if is_long else (max(lvl_price, wick_price, recent_high) + pad)
            risk = abs(current_price - sl)
            liquidity_only = profile.target_mode == "liquidity_only"
            tp = self._nearest_target(is_long, current_price, risk, profile.min_rr, profile.max_rr,
                all_liquidity, [] if liquidity_only else all_msnr,
                [] if liquidity_only else all_fvgs, None if liquidity_only else narrative)
            if tp is None or risk <= 0:
                count("reject_target_risk")
                continue

            rr = round(abs(tp - current_price) / risk, 2)
            confluences = [f"{lvl.get('status', 'UNKNOWN')} {lvl_type}", f"{lvl_tf.upper()} Key Level", "Rejection Candle"]
            score = 80
            direction_str = "bullish" if is_long else "bearish"

            if midnight_fibs:
                if (is_long and midnight_fibs["inBullishOte"]) or ((not is_long) and midnight_fibs["inBearishOte"]):
                    confluences.append("OTE Fib 61.8-78.6%")
                    score += 5
                if (is_long and midnight_fibs["sweptAsianLow"]) or ((not is_long) and midnight_fibs["sweptAsianHigh"]):
                    confluences.append("Asian Sweep")
                    score += 5
                if (is_long and midnight_fibs["po3Bias"] == "DISCOUNT_BELOW_MIDNIGHT") or ((not is_long) and midnight_fibs["po3Bias"] == "PREMIUM_ABOVE_MIDNIGHT"):
                    confluences.append("Midnight-open positioning")
                    score += 5
                if midnight_fibs["po3State"] == ("BULLISH_DISTRIBUTION" if is_long else "BEARISH_DISTRIBUTION"):
                    confluences.append("PO3 distribution")
                    score += 5
            if trend == direction_str:
                confluences.append(f"{trend.title()} Trend")
                score += 5
            if any(e.get("direction") == direction_str and e.get("type") == "CHoCH" and self._sec(e.get("time", 0)) == latest_ts for e in events[-8:]):
                confluences.append("LTF CHoCH")
                score += 5

            count("qualified_levels")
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
                "ltfTrigger": f"Fresh {lvl_tf.upper()} {lvl_type} Rejection",
                "htfZone": f"FRESH {lvl_type} ({lvl_price:.2f})",
                "confluences": confluences,
                "rationale": f"Untapped FRESH {lvl_tf.upper()} MSNR {lvl_type} at {lvl_price:.2f} rejected cleanly with {rr:.2f}R room to opposing liquidity.",
                "priorityScore": min(score, 100),
            })

        candidates.sort(
            key=lambda c: (c.get("priorityScore", 0), float(str(c.get("riskReward", "0")).split()[0])),
            reverse=True,
        )
        best_plan = candidates[0] if candidates else None
        active_playbook = best_plan["playbook"] if best_plan else (
            "AWAIT_MSNR_REACTION" if midnight_fibs and midnight_fibs["po3Bias"] != "NEUTRAL" else "SCANNING_15M_MSNR"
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
