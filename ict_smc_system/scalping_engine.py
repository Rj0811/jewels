"""Independent 5m/3m-context, 1m-execution scalping engine.

Paper signal generation only. It requires aligned context, a recent liquidity
sweep, a post-MSS execution FVG, a retest/rejection, and a structural 2R target.
"""
from typing import Any, Dict, Optional

import pandas as pd

from .strategy_signal import StrategySignal


class ScalpingStrategyEngine:
    strategy_name = "scalping"

    def __init__(self, min_rr: float = 2.0, max_mss_age_bars: int = 8,
                 max_fvg_age_bars: int = 6, max_candle_atr: float = 2.5):
        self.min_rr = float(min_rr)
        self.max_mss_age_bars = int(max_mss_age_bars)
        self.max_fvg_age_bars = int(max_fvg_age_bars)
        self.max_candle_atr = float(max_candle_atr)

    @staticmethod
    def _sec(value: Any) -> int:
        try:
            if isinstance(value, (int, float)):
                return int(value)
            return int(pd.Timestamp(value).timestamp())
        except (TypeError, ValueError, OverflowError):
            return 0

    @staticmethod
    def _trend(result: Optional[Dict[str, Any]]) -> str:
        return str((result or {}).get("structure", {}).get("trend", "neutral")).lower()

    def generate_signal(
        self,
        context_5m: Dict[str, Any],
        setup_3m: Dict[str, Any],
        execution_1m_df: pd.DataFrame,
        execution_1m: Dict[str, Any],
        current_price: float,
        curr_atr: float,
        blocking_pois: Optional[list] = None,
    ) -> Optional[Dict[str, Any]]:
        if execution_1m_df is None or len(execution_1m_df) < 4 or current_price <= 0 or curr_atr <= 0:
            return None

        trend_5m, trend_3m = self._trend(context_5m), self._trend(setup_3m)
        if trend_5m not in ("bullish", "bearish") or trend_3m != trend_5m:
            return None
        direction = trend_5m
        is_long = direction == "bullish"

        events = (execution_1m or {}).get("structure", {}).get("events", [])
        wanted = [
            event for event in events
            if event.get("direction") == direction
            and event.get("type") == "CHoCH"
            and event.get("displaced", False)
            and 0 <= len(execution_1m_df) - 1 - int(event.get("index", -1)) <= self.max_mss_age_bars
        ]
        if not wanted:
            return None
        mss = wanted[-1]
        mss_index = int(mss["index"])
        mss_time = self._sec(mss.get("time", execution_1m_df.index[mss_index]))

        # A sweep must have occurred recently in the execution stream.
        swept = [
            pool for pool in (execution_1m or {}).get("liquidityPools", [])
            if pool.get("swept")
            and pool.get("type") == ("sell_side" if is_long else "buy_side")
            and 0 < mss_time - self._sec(pool.get("raidTime") or 0) <= 12 * 60
        ]
        if not swept:
            return None

        # Only execution FVGs created after the confirming MSS qualify.
        fvgs = [
            zone for zone in (execution_1m or {}).get("fvg", [])
            if zone.get("type") == direction
            and not zone.get("broken", False) and not zone.get("mitigated", False)
            and self._sec(zone.get("time", 0)) > mss_time
            and 0 <= len(execution_1m_df) - 1 - next(
                (i for i, ts in enumerate(execution_1m_df.index)
                 if self._sec(ts) >= self._sec(zone.get("time", 0))), len(execution_1m_df)
            ) <= self.max_fvg_age_bars
        ]
        if not fvgs:
            return None

        zone = max(fvgs, key=lambda z: self._sec(z.get("time", 0)))
        z_low, z_high = float(zone["low"]), float(zone["high"])
        if z_high < z_low:
            z_low, z_high = z_high, z_low
        midpoint = (z_low + z_high) / 2.0

        # Retest must happen after FVG creation and after the MSS.
        zone_time = self._sec(zone["time"])
        post_zone = [
            i for i, ts in enumerate(execution_1m_df.index)
            if self._sec(ts) > zone_time and self._sec(ts) > mss_time
        ]
        if not post_zone:
            return None
        retest = any(
            float(execution_1m_df["low"].iloc[i]) <= z_high
            and float(execution_1m_df["high"].iloc[i]) >= z_low
            for i in post_zone if i == len(execution_1m_df) - 1
        )
        last = execution_1m_df.iloc[-1]
        o, h, low, close = (float(last[k]) for k in ("open", "high", "low", "close"))
        candle_range = h - low
        body = abs(close - o)
        if candle_range <= 0 or candle_range > curr_atr * self.max_candle_atr:
            return None
        if body / candle_range < 0.5:
            return None
        rejected = (close > o and close > midpoint) if is_long else (close < o and close < midpoint)
        if not retest or not rejected:
            return None

        # Use 50% FVG midpoint limit entry if the confirmation candle displaced far beyond the zone
        entry = float(current_price)
        if candle_range > curr_atr * 1.2:
            if is_long and z_high < current_price:
                entry = float(midpoint)
            elif (not is_long) and z_low > current_price:
                entry = float(midpoint)

        pad = max(curr_atr * 0.15, entry * 0.0001)
        stop = z_low - pad if is_long else z_high + pad
        risk = entry - stop if is_long else stop - entry
        if risk <= 0:
            return None

        # Reject if an opposing unmitigated HTF POI sits directly in front of entry
        if blocking_pois:
            for bp in blocking_pois:
                bp_dir = str(bp.get("direction", "")).lower()
                bp_low = float(bp.get("low", bp.get("price", 0)))
                bp_high = float(bp.get("high", bp.get("price", 0)))
                if is_long and bp_dir == "bearish" and entry < bp_low <= entry + risk * 0.5:
                    return None
                if (not is_long) and bp_dir == "bullish" and entry - risk * 0.5 <= bp_high < entry:
                    return None

        pools = [
            p for p in (execution_1m or {}).get("liquidityPools", [])
            if not p.get("swept")
        ]
        if is_long:
            targets = [float(p["price"]) for p in pools
                       if p.get("type") == "buy_side" and float(p["price"]) > entry
                       ]
            target = min(targets) if targets else None
        else:
            targets = [float(p["price"]) for p in pools
                       if p.get("type") == "sell_side" and float(p["price"]) < entry
                       ]
            target = max(targets) if targets else None
        if target is None or abs(target - entry) / risk < self.min_rr:
            return None

        rr = abs(target - entry) / risk
        return {
            "setupType": "LONG" if is_long else "SHORT",
            "status": "TRIGGERED_SCALP",
            "strategy": self.strategy_name,
            "contextTimeframe": "5m",
            "setupTimeframe": "3m",
            "executionTimeframe": "1m",
            "tf": "1m",
            "entryPrice": round(entry, 4),
            "stopLoss": round(stop, 4),
            "takeProfit": round(target, 4),
            "riskReward": f"{rr:.2f} R",
            "triggerTime": mss_time,
            "timestamp": self._sec(execution_1m_df.index[-1]),
            "ltfTrigger": "1m liquidity sweep + MSS + post-MSS FVG retest/rejection",
            "confluences": ["5m/3m trend alignment", "1m liquidity sweep",
                            "1m MSS", "Post-MSS FVG retest", "Noise-filtered rejection"],
            "rationale": "Aligned 5m context and 3m setup with confirmed 1m sweep, MSS and FVG retest.",
        }

    def analyze(self, **analysis_inputs) -> Optional[StrategySignal]:
        plan = self.generate_signal(**analysis_inputs)
        return StrategySignal.from_execution_plan(plan, strategy=self.strategy_name)
