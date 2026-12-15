"""Independent BOS/displacement continuation strategy engine.

This engine is intentionally separate from reversal logic: it requires a
directional BOS, not CHoCH, followed by a post-break FVG/OB retest and a
completed directional confirmation candle. It emits paper-mode candidates only.
"""
from typing import Any, Dict, List, Optional

import pandas as pd

from .strategy_signal import StrategySignal


class ContinuationStrategyEngine:
    strategy_name = "continuation"

    def __init__(self, min_rr: float = 2.0, max_bars_after_bos: int = 20):
        self.min_rr = float(min_rr)
        self.max_bars_after_bos = int(max_bars_after_bos)

    @staticmethod
    def _seconds(value: Any) -> int:
        try:
            return int(pd.Timestamp(value).timestamp()) if not isinstance(value, (int, float)) else int(value)
        except (TypeError, ValueError, OverflowError):
            return 0

    @staticmethod
    def _active(zone: Dict[str, Any]) -> bool:
        return not zone.get("broken", False) and not zone.get("mitigated", False)

    def generate_signal(
        self,
        current_tf: str,
        current_price: float,
        current_df: pd.DataFrame,
        current_res: Dict[str, Any],
        mtf_obs: Optional[List[Dict[str, Any]]] = None,
        mtf_fvgs: Optional[List[Dict[str, Any]]] = None,
        curr_atr: float = 0.0,
        blocking_pois: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Return a triggered continuation plan, or None when confirmation is absent."""
        if current_df is None or len(current_df) < 3 or current_price <= 0:
            return None

        events = (current_res or {}).get("structure", {}).get("events", [])
        bos_events = [
            event for event in events
            if event.get("type") == "BOS"
            and event.get("direction") in ("bullish", "bearish")
        ]
        if not bos_events:
            return None

        latest_index = len(current_df) - 1
        # Use only a recent, completed BOS. The current candle is treated as completed
        # by the caller, consistent with the existing analyzer's candle contract.
        recent_bos = [
            event for event in bos_events
            if 0 <= int(event.get("index", -1)) < latest_index
            and latest_index - int(event.get("index", -1)) <= self.max_bars_after_bos
        ]
        if not recent_bos:
            return None

        zones = [
            zone for zone in (mtf_fvgs or []) + (mtf_obs or [])
            if self._active(zone)
            and zone.get("type") in ("bullish", "bearish")
        ]
        latest = current_df.iloc[-1]
        o, h, low, close = (float(latest[k]) for k in ("open", "high", "low", "close"))
        candle_range = max(h - low, 0.0)
        body = abs(close - o)
        # A directional body must be meaningful relative to its own range.
        displacement = candle_range > 0 and body / candle_range >= 0.55

        for bos in reversed(recent_bos):
            direction = bos["direction"]
            if any(int(e.get("index", -1)) > int(bos["index"]) and e.get("direction") in ("bullish", "bearish") and e.get("direction") != direction for e in events):
                continue
            is_long = direction == "bullish"
            bos_time = self._seconds(bos.get("time", 0))
            post_bos = [
                zone for zone in zones
                if self._seconds(zone.get("time", 0)) > bos_time
                and zone.get("type") == direction
            ]
            if not post_bos:
                continue

            for zone in sorted(post_bos, key=lambda z: self._seconds(z.get("time", 0)), reverse=True):
                z_low, z_high = float(zone["low"]), float(zone["high"])
                if z_high < z_low:
                    z_low, z_high = z_high, z_low
                # Require a later candle to revisit the zone and the latest candle
                # to close directionally through its midpoint.
                post_indices = [
                    i for i, ts in enumerate(current_df.index)
                    if self._seconds(ts) > self._seconds(zone.get("time", 0))
                ]
                if not post_indices:
                    continue
                retested = any(
                    float(current_df["low"].iloc[i]) <= z_high
                    and float(current_df["high"].iloc[i]) >= z_low
                    for i in post_indices
                )
                midpoint = (z_low + z_high) / 2.0
                confirmed = displacement and (
                    (is_long and close > o and close > midpoint)
                    or (not is_long and close < o and close < midpoint)
                )
                if not retested or not confirmed:
                    continue

                # Use 50% zone midpoint limit entry if the confirmation candle displaced far beyond the zone
                entry = float(current_price)
                if curr_atr > 0 and candle_range > curr_atr * 1.2:
                    if is_long and z_high < current_price:
                        entry = float(midpoint)
                    elif (not is_long) and z_low > current_price:
                        entry = float(midpoint)

                atr_pad = max(float(curr_atr) * 0.2, entry * 0.00015)
                stop = z_low - atr_pad if is_long else z_high + atr_pad
                risk = entry - stop if is_long else stop - entry
                if risk <= 0:
                    continue

                # Reject if an opposing unmitigated HTF POI sits directly in front of entry
                if blocking_pois:
                    blocked = False
                    for bp in blocking_pois:
                        bp_dir = str(bp.get("direction", "")).lower()
                        bp_low = float(bp.get("low", bp.get("price", 0)))
                        bp_high = float(bp.get("high", bp.get("price", 0)))
                        if is_long and bp_dir == "bearish" and entry < bp_low <= entry + risk * 0.5:
                            blocked = True
                            break
                        if (not is_long) and bp_dir == "bullish" and entry - risk * 0.5 <= bp_high < entry:
                            blocked = True
                            break
                    if blocked:
                        continue

                # Use a visible opposing liquidity pool as target. Do not invent a
                # fallback target when structure offers no target with the required RR.
                pools = (current_res or {}).get("liquidityPools", [])
                if is_long:
                    targets = [
                        float(p["price"]) for p in pools
                        if p.get("type") == "buy_side" and not p.get("swept")
                        and float(p["price"]) > entry
                    ]
                    targets = [p for p in targets if (p - entry) / risk >= self.min_rr]
                    target = min(targets) if targets else None
                else:
                    targets = [
                        float(p["price"]) for p in pools
                        if p.get("type") == "sell_side" and not p.get("swept")
                        and float(p["price"]) < entry
                    ]
                    targets = [p for p in targets if (entry - p) / risk >= self.min_rr]
                    target = max(targets) if targets else None
                if target is None:
                    continue

                rr = abs(target - entry) / risk
                return {
                    "setupType": "LONG" if is_long else "SHORT",
                    "status": "TRIGGERED_CONTINUATION",
                    "strategy": self.strategy_name,
                    "contextTimeframe": zone.get("tf"),
                    "setupTimeframe": current_tf,
                    "executionTimeframe": current_tf,
                    "tf": zone.get("tf", current_tf),
                    "entryPrice": round(entry, 4),
                    "stopLoss": round(stop, 4),
                    "takeProfit": round(target, 4),
                    "riskReward": f"{rr:.2f} R",
                    "triggerTime": bos_time,
                    "timestamp": self._seconds(current_df.index[-1]),
                    "htfZone": f"{str(zone.get('tf', current_tf)).upper()} {zone.get('type', '').upper()} {'FVG' if zone in (mtf_fvgs or []) else 'OB'}",
                    "ltfTrigger": f"{current_tf} BOS + displacement + zone retest",
                    "confluences": ["Directional BOS", "Displacement", "Post-BOS FVG/OB retest"],
                    "rationale": "Continuation confirmed by directional BOS and displacement; reversal confirmation is not part of this setup."
                }
        return None

    def analyze(self, **analysis_inputs) -> Optional[StrategySignal]:
        plan = self.generate_signal(**analysis_inputs)
        return StrategySignal.from_execution_plan(plan, strategy=self.strategy_name)
