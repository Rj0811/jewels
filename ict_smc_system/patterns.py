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
    mitigated: bool = False
    mitigated_time: Optional[pd.Timestamp] = None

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
class LiquidityPool:
    price: float
    type: str  # 'BSL' (Buy-Side Liquidity) or 'SSL' (Sell-Side Liquidity)
    timestamp: pd.Timestamp
    touch_count: int
    swept: bool = False
    swept_time: Optional[pd.Timestamp] = None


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
                    type=SwingType.HIGH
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
                    type=SwingType.LOW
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
                        if fvg.check_mitigation(float(highs[j]), float(lows[j]), times[j]):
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
                        if fvg.check_mitigation(float(highs[j]), float(lows[j]), times[j]):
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
        mss_events: List[MSS] = []
        if not swings:
            return mss_events

        atr = self.compute_atr(df).bfill().values
        closes = df['close'].values
        opens = df['open'].values
        times = df.index
        n = len(df)

        swing_highs = [s for s in swings if s.type == SwingType.HIGH]
        swing_lows = [s for s in swings if s.type == SwingType.LOW]

        for i in range(len(df)):
            curr_c = closes[i]
            curr_o = opens[i]
            curr_atr = atr[i] if i < len(atr) and not np.isnan(atr[i]) else (abs(curr_c - curr_o) or 1.0)
            body_size = abs(curr_c - curr_o)
            disp_ratio = body_size / curr_atr if curr_atr > 0 else 1.0

            # 1. Bullish MSS: Candle closes above the most recent unviolated Swing High
            prior_highs = [s for s in swing_highs if s.index < i and not s.broken]
            if prior_highs:
                target_high = prior_highs[-1]
                # Break confirmed by close and displacement
                if curr_c > target_high.price and disp_ratio >= self.displacement_threshold and curr_c > curr_o:
                    target_high.broken = True
                    target_high.broken_by_time = times[i]
                    mss_events.append(MSS(
                        index=i,
                        timestamp=times[i],
                        direction=Direction.BULLISH,
                        break_price=float(curr_c),
                        broken_swing=target_high,
                        displacement_ratio=float(disp_ratio)
                    ))

            # 2. Bearish MSS: Candle closes below the most recent unviolated Swing Low
            prior_lows = [s for s in swing_lows if s.index < i and not s.broken]
            if prior_lows:
                target_low = prior_lows[-1]
                if curr_c < target_low.price and disp_ratio >= self.displacement_threshold and curr_c < curr_o:
                    target_low.broken = True
                    target_low.broken_by_time = times[i]
                    mss_events.append(MSS(
                        index=i,
                        timestamp=times[i],
                        direction=Direction.BEARISH,
                        break_price=float(curr_c),
                        broken_swing=target_low,
                        displacement_ratio=float(disp_ratio)
                    ))

        return mss_events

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
            triggers.append((m.index, m.direction, m.displacement_ratio))
        for f in fvgs:
            triggers.append((f.created_index, f.direction, 1.5))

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
                    displacement_ratio=float(disp)
                )

                # Check subsequent mitigation
                for j in range(ob_found_idx + 1, n):
                    if ob.check_mitigation(float(highs[j]), float(lows[j]), times[j]):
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
            anchor_high = max(recent_highs, key=lambda s: s.price)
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
            anchor_low = min(recent_lows, key=lambda s: s.price)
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
                avg_p = float(np.mean([c.price for c in cluster]))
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
                avg_p = float(np.mean([c.price for c in cluster]))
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

        return pools
