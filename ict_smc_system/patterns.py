"""
ICT / SMC Core Pattern Recognition Engine.

Implements institutional market structure identification:
- Swing Highs / Swing Lows (Fractal Pivot points)
- Market Structure Shift (MSS) / Change of Character (CHoCH) with displacement validation
- Fair Value Gaps (FVG) with dynamic bar-by-bar mitigation tracking
- Order Blocks (OB) with displacement confirmation and mitigation tracking
- Dealing Range, Equilibrium (50%), OTE, Premium & Discount Zones
- Buy-Side (BSL) and Sell-Side (SSL) Liquidity Pools
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Tuple
import numpy as np
import pandas as pd


class Direction(Enum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"


class SwingType(Enum):
    HIGH = "HIGH"
    LOW = "LOW"


@dataclass
class SwingPoint:
    index: int
    timestamp: pd.Timestamp
    price: float
    type: SwingType
    confirmed_index: Optional[int] = None
    confirmed_time: Optional[pd.Timestamp] = None
    broken: bool = False
    broken_by_time: Optional[pd.Timestamp] = None


@dataclass
class FVG:
    id: str
    direction: Direction
    top: float
    bottom: float
    midpoint: float  # Consequent Encroachment (50% level of FVG)
    created_time: pd.Timestamp
    created_index: int
    mitigated: bool = False
    mitigated_time: Optional[pd.Timestamp] = None
    touched_time: Optional[pd.Timestamp] = None
    filled_time: Optional[pd.Timestamp] = None
    invalidated_time: Optional[pd.Timestamp] = None

    def update_lifecycle(self, high: float, low: float, close: float, timestamp: pd.Timestamp) -> None:
        if self.invalidated_time is not None:
            return
        if low <= self.top and high >= self.bottom and self.touched_time is None:
            self.touched_time = timestamp
        bullish = self.direction == Direction.BULLISH
        if (low <= self.bottom if bullish else high >= self.top) and self.filled_time is None:
            self.filled_time = timestamp
        if close < self.bottom if bullish else close > self.top:
            self.invalidated_time = timestamp
        self.check_mitigation(high, low, timestamp)

    @property
    def lifecycle(self) -> str:
        if self.invalidated_time is not None:
            return "INVALIDATED"
        if self.filled_time is not None:
            return "FILLED"
        if self.mitigated:
            return "MITIGATED"
        if self.touched_time is not None:
            return "TOUCHED"
        return "FRESH"


    def check_mitigation(self, current_high: float, current_low: float, timestamp: pd.Timestamp) -> bool:
        if self.mitigated:
            return True
        if self.direction == Direction.BULLISH:
            # Bullish FVG is mitigated once price fills down to Consequent Encroachment (50% midpoint)
            if current_low <= self.midpoint:
                self.mitigated = True
                self.mitigated_time = timestamp
                return True
        elif self.direction == Direction.BEARISH:
            # Bearish FVG is mitigated once price rallies up to Consequent Encroachment (50% midpoint)
            if current_high >= self.midpoint:
                self.mitigated = True
                self.mitigated_time = timestamp
                return True
        return False


@dataclass
class OrderBlock:
    id: str
    direction: Direction
    top: float
    bottom: float
    candle_time: pd.Timestamp
    candle_index: int
    displacement_ratio: float
    confirmed_time: Optional[pd.Timestamp] = None
    mitigated: bool = False
    mitigated_time: Optional[pd.Timestamp] = None
    touched_time: Optional[pd.Timestamp] = None
    filled_time: Optional[pd.Timestamp] = None
    invalidated_time: Optional[pd.Timestamp] = None

    def update_lifecycle(self, high: float, low: float, close: float, timestamp: pd.Timestamp) -> None:
        if self.invalidated_time is not None:
            return
        if low <= self.top and high >= self.bottom and self.touched_time is None:
            self.touched_time = timestamp
        bullish = self.direction == Direction.BULLISH
        if (low <= self.bottom if bullish else high >= self.top) and self.filled_time is None:
            self.filled_time = timestamp
        if close < self.bottom if bullish else close > self.top:
            self.invalidated_time = timestamp
        self.check_mitigation(high, low, timestamp)

    @property
    def lifecycle(self) -> str:
        if self.invalidated_time is not None:
            return "INVALIDATED"
        if self.filled_time is not None:
            return "FILLED"
        if self.mitigated:
            return "MITIGATED"
        if self.touched_time is not None:
            return "TOUCHED"
        return "FRESH"


    def check_mitigation(self, current_high: float, current_low: float, timestamp: pd.Timestamp) -> bool:
        if self.mitigated:
            return True
        if self.direction == Direction.BULLISH:
            # Bullish OB mitigated when price retraces back down into it
            if current_low <= self.top:
                self.mitigated = True
                self.mitigated_time = timestamp
                return True
        elif self.direction == Direction.BEARISH:
            # Bearish OB mitigated when price retraces back up into it
            if current_high >= self.bottom:
                self.mitigated = True
                self.mitigated_time = timestamp
                return True
        return False


@dataclass
class MSS:
    index: int
    timestamp: pd.Timestamp
    direction: Direction
    break_price: float
    broken_swing: SwingPoint
    displacement_ratio: float
    has_fvg: bool = False
    event_type: str = 'BOS'
    displaced: bool = False


@dataclass
class DealingRange:
    swing_high: float
    swing_low: float
    equilibrium: float
    ote_618: float
    ote_705: float
    ote_786: float
    direction: Direction
    anchor_time: Optional[pd.Timestamp] = None

    @property
    def range_size(self) -> float:
        return abs(self.swing_high - self.swing_low)

    def classify_zone(self, price: float) -> str:
        """Classifies price as Premium (>50%) or Discount (<50%)."""
        if price >= self.equilibrium:
            return "PREMIUM"
        else:
            return "DISCOUNT"


@dataclass
class ManipulationSD:
    """AOX / ICT Manipulation-Leg Standard Deviation Projection."""
    direction: str  # 'bullish' (downward manip -> upward SD) or 'bearish' (upward manip -> downward SD)
    leg_start_time: pd.Timestamp
    leg_end_time: pd.Timestamp
    mss_time: Optional[pd.Timestamp]
    leg_high: float
    leg_low: float
    leg_size: float
    swept_liquidity: bool
    mss_type: str  # 'CHoCH', 'BOS', or 'SWING'
    levels: Dict[str, float]
    hit_levels: Dict[str, bool]
    sniper_ote_zone: Tuple[float, float]


@dataclass
class LiquidityPool:
    price: float
    type: str  # 'BSL' (Buy-Side Liquidity) or 'SSL' (Sell-Side Liquidity)
    timestamp: pd.Timestamp
    touch_count: int
    swept: bool = False
    swept_time: Optional[pd.Timestamp] = None
    raid_time: Optional[pd.Timestamp] = None


class SMCPatternEngine:
    """
    Core quant engine implementing ICT & SMC pattern recognition algorithms.
    """

    def __init__(
        self,
        swing_left_bars: int = 3,
        swing_right_bars: int = 3,
        displacement_threshold: float = 1.3,
        fvg_min_gap_pct: float = 0.0002
    ):
        self.swing_left_bars = swing_left_bars
        self.swing_right_bars = swing_right_bars
        self.displacement_threshold = displacement_threshold
        self.fvg_min_gap_pct = fvg_min_gap_pct

    def compute_atr(self, df: pd.DataFrame, period: int = 14) -> pd.Series:
        """Calculates Average True Range."""
        high = df['high']
        low = df['low']
        close_prev = df['close'].shift(1)

        tr1 = high - low
        tr2 = (high - close_prev).abs()
        tr3 = (low - close_prev).abs()
        tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
        return tr.rolling(window=period).mean()

    def detect_swings(self, df: pd.DataFrame) -> List[SwingPoint]:
        """
        Detects fractal Swing Highs and Swing Lows with symmetric left and right confirmation bars.
        """
        swings: List[SwingPoint] = []
        n = len(df)
        highs = df['high'].values
        lows = df['low'].values
        timestamps = df.index

        lb = self.swing_left_bars
        rb = self.swing_right_bars

        for i in range(lb, n - rb):
            curr_h = highs[i]
            curr_l = lows[i]

            # Check Swing High
            is_high = True
            for k in range(1, lb + 1):
                if highs[i - k] >= curr_h:
                    is_high = False
                    break
            if is_high:
                for k in range(1, rb + 1):
                    if highs[i + k] > curr_h:
                        is_high = False
                        break
            if is_high:
                swings.append(SwingPoint(
                    index=i,
                    timestamp=timestamps[i],
                    price=float(curr_h),
                    type=SwingType.HIGH,
                    confirmed_index=i + rb,
                    confirmed_time=timestamps[i + rb]
                ))

            # Check Swing Low
            is_low = True
            for k in range(1, lb + 1):
                if lows[i - k] <= curr_l:
                    is_low = False
                    break
            if is_low:
                for k in range(1, rb + 1):
                    if lows[i + k] < curr_l:
                        is_low = False
                        break
            if is_low:
                swings.append(SwingPoint(
                    index=i,
                    timestamp=timestamps[i],
                    price=float(curr_l),
                    type=SwingType.LOW,
                    confirmed_index=i + rb,
                    confirmed_time=timestamps[i + rb]
                ))

        swings.sort(key=lambda s: s.index)
        return swings

    def detect_fvgs(self, df: pd.DataFrame) -> List[FVG]:
        """
        Identifies 3-candle Fair Value Gaps (FVG) and computes dynamic mitigation across subsequent bars.
        """
        fvgs: List[FVG] = []
        n = len(df)
        if n < 3:
            return fvgs

        highs = df['high'].values
        lows = df['low'].values
        closes = df['close'].values
        opens = df['open'].values
        times = df.index

        for i in range(2, n):
            # Bullish FVG: Low[i] > High[i-2] with strong bullish candle[i-1]
            if lows[i] > highs[i - 2]:
                gap_size = lows[i] - highs[i - 2]
                pct_gap = gap_size / closes[i - 1]
                if pct_gap >= self.fvg_min_gap_pct and closes[i - 1] > opens[i - 1]:
                    top = float(lows[i])
                    bottom = float(highs[i - 2])
                    fvg = FVG(
                        id=f"BULL_FVG_{i-1}",
                        direction=Direction.BULLISH,
                        top=top,
                        bottom=bottom,
                        midpoint=(top + bottom) / 2.0,
                        created_time=times[i],
                        created_index=i
                    )
                    # Check mitigation on bars following creation
                    for j in range(i + 1, n):
                        fvg.update_lifecycle(float(highs[j]), float(lows[j]), float(closes[j]), times[j])
                        if fvg.invalidated_time is not None:
                            break
                    fvgs.append(fvg)

            # Bearish FVG: High[i] < Low[i-2] with strong bearish candle[i-1]
            elif highs[i] < lows[i - 2]:
                gap_size = lows[i - 2] - highs[i]
                pct_gap = gap_size / closes[i - 1]
                if pct_gap >= self.fvg_min_gap_pct and closes[i - 1] < opens[i - 1]:
                    top = float(lows[i - 2])
                    bottom = float(highs[i])
                    fvg = FVG(
                        id=f"BEAR_FVG_{i-1}",
                        direction=Direction.BEARISH,
                        top=top,
                        bottom=bottom,
                        midpoint=(top + bottom) / 2.0,
                        created_time=times[i],
                        created_index=i
                    )
                    for j in range(i + 1, n):
                        fvg.update_lifecycle(float(highs[j]), float(lows[j]), float(closes[j]), times[j])
                        if fvg.invalidated_time is not None:
                            break
                    fvgs.append(fvg)

        return fvgs

    def detect_mss(
        self,
        df: pd.DataFrame,
        swings: List[SwingPoint]
    ) -> List[MSS]:
        """
        Detects Market Structure Shifts (MSS / CHoCH) where price aggressively breaks
        a prior significant swing point with displacement (candle body close beyond level).
        """
        # Recompute from confirmed pivots; never reuse prior mutable break state.
        from dataclasses import replace
        pivots = [replace(p, broken=False, broken_by_time=None) for p in swings]
        events = []
        trend = None
        atr = self.compute_atr(df).shift(1)
        for i, (t, row) in enumerate(df.iterrows()):
            close, op = float(row.close), float(row.open)
            baseline = atr.iloc[i]
            ratio = abs(close - op) / baseline if pd.notna(baseline) and baseline > 0 else 0.0
            for kind, direction in ((SwingType.HIGH, Direction.BULLISH), (SwingType.LOW, Direction.BEARISH)):
                eligible = [p for p in pivots if p.type == kind and not p.broken
                            and (p.confirmed_index if p.confirmed_index is not None else p.index) < i]
                crossed = [p for p in eligible if (close > p.price if kind == SwingType.HIGH else close < p.price)]
                if not crossed:
                    continue
                for p in crossed:
                    p.broken = True
                    p.broken_by_time = t
                if not eligible or eligible[-1] not in crossed:
                    continue
                target = eligible[-1]
                displaced = bool(ratio >= self.displacement_threshold and (close > op if kind == SwingType.HIGH else close < op))
                event_type = "BOS" if trend is None or trend == direction else "CHoCH"
                trend = direction
                events.append(MSS(i, t, direction, close, target, float(ratio),
                                  event_type=event_type, displaced=displaced))
        return events

    def detect_order_blocks(
        self,
        df: pd.DataFrame,
        mss_events: List[MSS],
        fvgs: List[FVG]
    ) -> List[OrderBlock]:
        """
        Identifies Order Blocks: The last opposing candle prior to an impulsive
        displacement leg that causes an MSS or forms an FVG.
        """
        order_blocks: List[OrderBlock] = []
        closes = df['close'].values
        opens = df['open'].values
        highs = df['high'].values
        lows = df['low'].values
        times = df.index
        n = len(df)

        # Build candidate triggers from MSS events and FVGs
        triggers: List[Tuple[int, Direction, float]] = []
        for m in mss_events:
            if m.displaced:
                triggers.append((m.index, m.direction, m.displacement_ratio))
        for f in fvgs:
            middle = f.created_index - 1
            atr = self.compute_atr(df).iloc[middle]
            if pd.notna(atr) and atr > 0:
                triggers.append((f.created_index, f.direction, float(abs(closes[middle] - opens[middle]) / atr)))

        # Sort triggers by bar index
        triggers.sort(key=lambda x: x[0])

        processed_indices = set()
        for idx, direction, disp in triggers:
            # Look backwards up to 6 bars for the originating opposing candle
            lookback = min(idx, 6)
            ob_found_idx = None

            if direction == Direction.BULLISH:
                # Find last bearish candle (close < open)
                for k in range(1, lookback + 1):
                    cand_idx = idx - k
                    if closes[cand_idx] <= opens[cand_idx]:
                        ob_found_idx = cand_idx
                        break
            elif direction == Direction.BEARISH:
                # Find last bullish candle (close > open)
                for k in range(1, lookback + 1):
                    cand_idx = idx - k
                    if closes[cand_idx] >= opens[cand_idx]:
                        ob_found_idx = cand_idx
                        break

            if ob_found_idx is not None and ob_found_idx not in processed_indices:
                processed_indices.add(ob_found_idx)
                ob = OrderBlock(
                    id=f"{direction.value}_OB_{ob_found_idx}",
                    direction=direction,
                    top=float(highs[ob_found_idx]),
                    bottom=float(lows[ob_found_idx]),
                    candle_time=times[ob_found_idx],
                    candle_index=ob_found_idx,
                    displacement_ratio=float(disp),
                    confirmed_time=times[idx]
                )

                # Check subsequent mitigation
                for j in range(idx + 1, n):
                    ob.update_lifecycle(float(highs[j]), float(lows[j]), float(closes[j]), times[j])
                    if ob.invalidated_time is not None:
                        break

                order_blocks.append(ob)

        return order_blocks

    def calculate_dealing_range(
        self,
        swings: List[SwingPoint],
        df: Optional[pd.DataFrame] = None,
        mss_events: Optional[List[MSS]] = None
    ) -> Optional[DealingRange]:
        """
        Calculates the active structural dealing range, Equilibrium (50%),
        OTE levels (61.8%, 70.5%, 78.6%), and Premium/Discount boundaries.
        Anchors cleanly to the structural expansion leg so rangeHigh > rangeLow always holds.
        """
        highs = [s for s in swings if s.type == SwingType.HIGH]
        lows = [s for s in swings if s.type == SwingType.LOW]

        if not highs or not lows:
            return None

        # Determine directional flow from latest MSS if available, else latest swing order
        if mss_events:
            direction = mss_events[-1].direction
        else:
            direction = Direction.BULLISH if highs[-1].index > lows[-1].index else Direction.BEARISH

        recent_highs = highs[-6:]
        recent_lows = lows[-6:]

        if direction == Direction.BEARISH:
            # Bearish expansion: from major prior Swing High down to subsequent lowest Low
            eligible = [p for p in highs if not mss_events or p.index < mss_events[-1].index]
            anchor_high = eligible[-1] if eligible else recent_highs[-1]
            anchor_time = anchor_high.timestamp
            sh = anchor_high.price
            post_lows = [s.price for s in lows if s.index >= anchor_high.index]
            if df is not None and len(df) > anchor_high.index:
                sl = float(df['low'].iloc[anchor_high.index:].min())
            elif post_lows:
                sl = min(post_lows)
            else:
                sl = min(s.price for s in recent_lows)
        else:
            # Bullish expansion: from major prior Swing Low up to subsequent highest High
            eligible = [p for p in lows if not mss_events or p.index < mss_events[-1].index]
            anchor_low = eligible[-1] if eligible else recent_lows[-1]
            anchor_time = anchor_low.timestamp
            sl = anchor_low.price
            post_highs = [s.price for s in highs if s.index >= anchor_low.index]
            if df is not None and len(df) > anchor_low.index:
                sh = float(df['high'].iloc[anchor_low.index:].max())
            elif post_highs:
                sh = max(post_highs)
            else:
                sh = max(s.price for s in recent_highs)

        # Safety fallback if structural anchor happened to overlap
        if sh <= sl:
            sh = max(s.price for s in recent_highs)
            sl = min(s.price for s in recent_lows)
            anchor_time = None
            if df is not None and len(df) > 0:
                tail = df.iloc[-min(len(df), 80):]
                sh = max(sh, float(tail['high'].max()))
                sl = min(sl, float(tail['low'].min()))

        if sh <= sl:
            return None

        eq = (sh + sl) / 2.0
        range_span = sh - sl

        if direction == Direction.BULLISH:
            # Retracement levels from top down (discount buy zone)
            ote_618 = sh - (0.618 * range_span)
            ote_705 = sh - (0.705 * range_span)
            ote_786 = sh - (0.786 * range_span)
        else:
            # Retracement levels from bottom up (premium sell zone)
            ote_618 = sl + (0.618 * range_span)
            ote_705 = sl + (0.705 * range_span)
            ote_786 = sl + (0.786 * range_span)

        return DealingRange(
            swing_high=float(sh),
            swing_low=float(sl),
            equilibrium=float(eq),
            ote_618=float(ote_618),
            ote_705=float(ote_705),
            ote_786=float(ote_786),
            direction=direction,
            anchor_time=anchor_time
        )

    def detect_liquidity_pools(
        self,
        df: pd.DataFrame,
        swings: List[SwingPoint],
        cluster_tolerance: float = 0.0006
    ) -> List[LiquidityPool]:
        """
        Detects Buy-Side Liquidity (Equal Highs) and Sell-Side Liquidity (Equal Lows).
        Uses a relative percentage tolerance (0.06%) so it scales dynamically across
        crypto, gold, forex, and equities without fixed dollar amounts.
        """
        pools: List[LiquidityPool] = []
        highs = [s for s in swings if s.type == SwingType.HIGH]
        lows = [s for s in swings if s.type == SwingType.LOW]
        n = len(df)
        df_highs = df['high'].values
        df_lows = df['low'].values
        times = df.index

        # Cluster Buy-Side Liquidity (Equal Highs - EQH)
        clustered_high_indices = set()
        for i in range(len(highs)):
            if highs[i].index in clustered_high_indices:
                continue
            base_p = highs[i].price
            cluster = [highs[i]]
            for j in range(i + 1, len(highs)):
                if abs(highs[j].price - base_p) / max(base_p, 1) <= cluster_tolerance:
                    cluster.append(highs[j])

            if len(cluster) >= 2:
                for c in cluster:
                    clustered_high_indices.add(c.index)
                avg_p = float(max(c.price for c in cluster))
                pool = LiquidityPool(
                    price=avg_p,
                    type='BSL',
                    timestamp=cluster[0].timestamp,
                    touch_count=len(cluster)
                )
                # Check if swept by subsequent prices
                start_idx = cluster[-1].index
                for k in range(start_idx + 1, n):
                    if df_highs[k] >= avg_p:
                        pool.swept = True
                        pool.swept_time = times[k]
                        break
                pools.append(pool)

        # Cluster Sell-Side Liquidity (Equal Lows - EQL)
        clustered_low_indices = set()
        for i in range(len(lows)):
            if lows[i].index in clustered_low_indices:
                continue
            base_p = lows[i].price
            cluster = [lows[i]]
            for j in range(i + 1, len(lows)):
                if abs(lows[j].price - base_p) / max(base_p, 1) <= cluster_tolerance:
                    cluster.append(lows[j])

            if len(cluster) >= 2:
                for c in cluster:
                    clustered_low_indices.add(c.index)
                avg_p = float(min(c.price for c in cluster))
                pool = LiquidityPool(
                    price=avg_p,
                    type='SSL',
                    timestamp=cluster[0].timestamp,
                    touch_count=len(cluster)
                )
                start_idx = cluster[-1].index
                for k in range(start_idx + 1, n):
                    if df_lows[k] <= avg_p:
                        pool.swept = True
                        pool.swept_time = times[k]
                        break
                pools.append(pool)

        # Single major unswept swing highs (Buy-side liquidity / Buy stops - BSL)
        for h in highs:
            if h.index in clustered_high_indices:
                continue
            start_idx = h.index
            is_swept = False
            swept_t = None
            for k in range(start_idx + 1, n):
                if df_highs[k] >= h.price:
                    is_swept = True
                    swept_t = times[k]
                    break
            
            already_covered = any(abs(p.price - h.price) / max(h.price, 1) <= cluster_tolerance for p in pools if p.type == 'BSL')
            if not already_covered:
                pool = LiquidityPool(
                    price=float(h.price),
                    type='BSL',
                    timestamp=h.timestamp,
                    touch_count=1
                )
                pool.swept = is_swept
                pool.swept_time = swept_t
                pools.append(pool)

        # Single major unswept swing lows (Sell-side liquidity / Sell stops - SSL)
        for l in lows:
            if l.index in clustered_low_indices:
                continue
            start_idx = l.index
            is_swept = False
            swept_t = None
            for k in range(start_idx + 1, n):
                if df_lows[k] <= l.price:
                    is_swept = True
                    swept_t = times[k]
                    break

            already_covered = any(abs(p.price - l.price) / max(l.price, 1) <= cluster_tolerance for p in pools if p.type == 'SSL')
            if not already_covered:
                pool = LiquidityPool(
                    price=float(l.price),
                    type='SSL',
                    timestamp=l.timestamp,
                    touch_count=1
                )
                pool.swept = is_swept
                pool.swept_time = swept_t
                pools.append(pool)

        for pool in pools:
            if pool.swept_time is not None:
                candle = df.loc[pool.swept_time]
                if pool.type == 'BSL' and candle.high > pool.price and candle.close < pool.price:
                    pool.raid_time = pool.swept_time
                elif pool.type == 'SSL' and candle.low < pool.price and candle.close > pool.price:
                    pool.raid_time = pool.swept_time
        return pools

    def detect_manipulation_sd(
        self,
        df: pd.DataFrame,
        swings: List[SwingPoint],
        mss_events: Optional[List[MSS]] = None
    ) -> Optional[ManipulationSD]:
        """
        Detects the active ICT / AOX Manipulation Leg and computes Standard Deviation
        projections (-1.0, -1.5, -2.0, -2.5, -4.0 SD) plus the AOX Sniper OTE zone.

        - Bearish expansion: price manipulates UP (leg_low -> leg_high, sweeping BSL),
          then shifts bearish (MSS/CHoCH). Negative SDs project BELOW leg_low:
          level(-k) = leg_low - k * (leg_high - leg_low).
        - Bullish expansion: price manipulates DOWN (leg_high -> leg_low, sweeping SSL),
          then shifts bullish (MSS/CHoCH). Negative SDs project ABOVE leg_high:
          level(-k) = leg_high + k * (leg_high - leg_low).
        """
        if df is None or len(df) < 5 or not swings:
            return None

        swing_highs = [s for s in swings if s.type == SwingType.HIGH]
        swing_lows = [s for s in swings if s.type == SwingType.LOW]
        if not swing_highs or not swing_lows:
            return None

        times = df.index
        df_highs = df['high'].values
        df_lows = df['low'].values
        last_close = float(df['close'].iloc[-1])

        atr_series = self.compute_atr(df)
        curr_atr = float(atr_series.iloc[-1]) if len(atr_series) > 0 and not np.isnan(atr_series.iloc[-1]) else 0.0
        min_span = max(curr_atr * 0.30, last_close * 0.0005)

        def build_projection(
            dir_str: str,
            m_low: float,
            m_high: float,
            start_time: pd.Timestamp,
            end_time: pd.Timestamp,
            extreme_idx: int,
            mss_idx: Optional[int],
            mss_t: Optional[pd.Timestamp],
            ev_label: str,
            swept: bool
        ) -> Optional[Tuple[ManipulationSD, bool]]:
            span = m_high - m_low
            if span <= min_span:
                return None

            check_from = (mss_idx + 1) if mss_idx is not None else (extreme_idx + 1)
            sd_ratios = (1.0, 1.5, 2.0, 2.5, 4.0)
            if dir_str == "bearish":
                levels: Dict[str, float] = {
                    "1.0": float(m_high),
                    "0.5": float(m_low + 0.5 * span),
                    "0.0": float(m_low),
                }
                for r in sd_ratios:
                    levels[f"-{r:g}"] = float(m_low - r * span)
                sniper_ote = (float(m_low + 0.618 * span), float(m_low + 0.786 * span))
                post_low = float(np.min(df_lows[extreme_idx + 1:])) if extreme_idx + 1 < len(df_lows) else last_close
                post_high = float(np.max(df_highs[check_from:])) if check_from < len(df_highs) else last_close
                hit_levels = {f"-{r:g}": bool(post_low <= levels[f"-{r:g}"]) for r in sd_ratios}
                invalidated = bool(post_high > m_high)
            else:
                levels = {
                    "1.0": float(m_low),
                    "0.5": float(m_high - 0.5 * span),
                    "0.0": float(m_high),
                }
                for r in sd_ratios:
                    levels[f"-{r:g}"] = float(m_high + r * span)
                sniper_ote = (float(m_high - 0.786 * span), float(m_high - 0.618 * span))
                post_high = float(np.max(df_highs[extreme_idx + 1:])) if extreme_idx + 1 < len(df_highs) else last_close
                post_low = float(np.min(df_lows[check_from:])) if check_from < len(df_lows) else last_close
                hit_levels = {f"-{r:g}": bool(post_high >= levels[f"-{r:g}"]) for r in sd_ratios}
                invalidated = bool(post_low < m_low)

            return ManipulationSD(
                direction=dir_str,
                leg_start_time=start_time,
                leg_end_time=end_time,
                mss_time=mss_t,
                leg_high=float(m_high),
                leg_low=float(m_low),
                leg_size=float(span),
                swept_liquidity=swept,
                mss_type=ev_label,
                levels=levels,
                hit_levels=hit_levels,
                sniper_ote_zone=sniper_ote
            ), invalidated

        # Label MSS events sequentially as CHoCH vs BOS so we prioritize active reversal/expansion legs
        labeled_mss: List[Tuple[MSS, str]] = []
        trend = "bullish"
        for m in (mss_events or []):
            is_bull = m.direction == Direction.BULLISH
            ev_type = "CHoCH" if (is_bull and trend == "bearish") or (not is_bull and trend == "bullish") else "BOS"
            trend = "bullish" if is_bull else "bearish"
            labeled_mss.append((m, ev_type))

        fallback_sd: Optional[ManipulationSD] = None

        for m, ev_type in reversed(labeled_mss):
            if m.direction == Direction.BEARISH:
                candidates = [h for h in swing_highs if h.index < m.index and h.index >= max(0, m.broken_swing.index - 3)]
                if not candidates:
                    candidates = [h for h in swing_highs if h.index < m.index]
                if not candidates:
                    continue
                peak = max(candidates, key=lambda h: h.price)
                prior_lows = [l for l in swing_lows if l.index < peak.index]
                origin = prior_lows[-1] if prior_lows else m.broken_swing
                if origin.index >= m.index:
                    continue
                seg_highs = df_highs[origin.index : m.index + 1]
                rel_peak = int(np.argmax(seg_highs))
                peak_idx = origin.index + rel_peak
                m_high = float(max(peak.price, float(df_highs[peak_idx])))
                peak_time = times[peak_idx] if float(df_highs[peak_idx]) > peak.price else peak.timestamp
                swept = any(h.price < m_high for h in swing_highs if h.index < origin.index and origin.index - h.index <= 40)
                built = build_projection(
                    "bearish", float(origin.price), m_high,
                    origin.timestamp, peak_time, peak_idx,
                    m.index, m.timestamp, ev_type, swept
                )
            else:
                candidates = [l for l in swing_lows if l.index < m.index and l.index >= max(0, m.broken_swing.index - 3)]
                if not candidates:
                    candidates = [l for l in swing_lows if l.index < m.index]
                if not candidates:
                    continue
                trough = min(candidates, key=lambda l: l.price)
                prior_highs = [h for h in swing_highs if h.index < trough.index]
                origin = prior_highs[-1] if prior_highs else m.broken_swing
                if origin.index >= m.index:
                    continue
                seg_lows = df_lows[origin.index : m.index + 1]
                rel_trough = int(np.argmin(seg_lows))
                trough_idx = origin.index + rel_trough
                m_low = float(min(trough.price, float(df_lows[trough_idx])))
                trough_time = times[trough_idx] if float(df_lows[trough_idx]) < trough.price else trough.timestamp
                swept = any(l.price > m_low for l in swing_lows if l.index < origin.index and origin.index - l.index <= 40)
                built = build_projection(
                    "bullish", m_low, float(origin.price),
                    origin.timestamp, trough_time, trough_idx,
                    m.index, m.timestamp, ev_type, swept
                )

            if built is not None:
                sd, is_invalid = built
                if fallback_sd is None:
                    fallback_sd = sd
                # Return the newest non-invalidated structural Manipulation Leg
                if not is_invalid:
                    return sd

        if fallback_sd is not None:
            return fallback_sd

        # Swing fallback if no MSS exists
        last_h = swing_highs[-1]
        last_l = swing_lows[-1]
        if last_h.index > last_l.index and last_h.price > last_l.price:
            built = build_projection("bearish", float(last_l.price), float(last_h.price), last_l.timestamp, last_h.timestamp, last_h.index, None, None, "SWING", False)
            return built[0] if built else None
        if last_l.index > last_h.index and last_h.price > last_l.price:
            built = build_projection("bullish", float(last_l.price), float(last_h.price), last_h.timestamp, last_l.timestamp, last_l.index, None, None, "SWING", False)
            return built[0] if built else None
        return None
