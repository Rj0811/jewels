"""
Malaysian Support and Resistance (MSNR) Engine.
Implements institutional Price Action & SMC-aligned MSNR concepts:
1. A-Shape Key Resistance (Body Junction / Open-Close transition of Bull->Bear reversal)
2. V-Shape Key Support (Body Junction / Open-Close transition of Bear->Bull reversal)
3. Fresh vs. Unfresh / Tested Level Tracking (Untapped liquidity reaction zones)
4. RBS (Resistance Become Support) & SBR (Support Become Resistance) Role Reversals
5. QML (Quasimodo Over-Under Reversal Structures)
"""

from dataclasses import dataclass
from enum import Enum
from typing import List, Dict, Any, Optional
import numpy as np
import pandas as pd


class MSNRType(Enum):
    A_SHAPE = "A_RESISTANCE"
    V_SHAPE = "V_SUPPORT"
    RBS = "RBS"  # Resistance Become Support
    SBR = "SBR"  # Support Become Resistance
    QML = "QML"  # Quasimodo Level


class MSNRStatus(Enum):
    FRESH = "FRESH"      # Untested: highest probability institutional reaction
    TESTED = "TESTED"    # Retested: orders partially or fully absorbed
    BROKEN = "BROKEN"    # Candle body closed beyond wick extreme


@dataclass
class MSNRLevel:
    price: float           # Body junction line (primary level)
    wick_price: float      # Wick extreme (rejection boundary)
    level_type: MSNRType
    status: MSNRStatus
    timestamp: pd.Timestamp
    index: int
    test_count: int = 0
    broken_time: Optional[pd.Timestamp] = None
    tf: str = "15m"
    is_htf: bool = False


class MSNREngine:
    """
    Quant engine for Malaysian Support and Resistance (MSNR) detection.
    """

    def __init__(self, swing_window: int = 2, rel_tolerance: float = 0.0010):
        self.swing_window = swing_window
        self.rel_tolerance = rel_tolerance

    def detect_msnr_levels(self, df: pd.DataFrame, tf: str = "15m") -> List[MSNRLevel]:
        """
        Scans OHLCV series for A-Shape (Resistance), V-Shape (Support),
        RBS, SBR, and QML levels, computing retest and fresh status.
        """
        if len(df) < 5:
            return []

        n = len(df)
        opens = df['open'].values
        highs = df['high'].values
        lows = df['low'].values
        closes = df['close'].values
        times = df.index

        levels: List[MSNRLevel] = []

        # 1. Detect A-Shape (Resistance) and V-Shape (Support) junctions
        dep_pct = 0.0020  # Minimum 0.20% departure required to confirm a genuine swing

        for i in range(2, n - 2):
            prev_bull = closes[i - 1] > opens[i - 1]
            prev_bear = closes[i - 1] < opens[i - 1]
            curr_bull = closes[i] > opens[i]
            curr_bear = closes[i] < opens[i]

            # A-Shape Resistance: Green candle followed immediately by Red candle at a peak
            if prev_bull and curr_bear:
                peak_high = max(highs[i - 1], highs[i])
                left_high = max(highs[max(0, i - self.swing_window - 1):i - 1]) if i > 2 else peak_high - 1
                right_high = max(highs[i + 1:min(n, i + self.swing_window + 1)])

                if peak_high >= left_high and peak_high >= right_high:
                    body_line = max(opens[i], closes[i - 1])
                    wick_line = peak_high

                    # Evaluate departure and subsequent price action
                    departed = False
                    dep_threshold = body_line * (1 - dep_pct)
                    test_count = 0
                    in_zone = False
                    broken = False
                    broken_t = None

                    for k in range(i + 1, n):
                        if not departed:
                            if lows[k] <= dep_threshold:
                                departed = True
                        else:
                            # Genuine retest visit: price returns to the body junction after departure
                            touching = highs[k] >= body_line * (1 - self.rel_tolerance)
                            if touching and not in_zone:
                                test_count += 1
                                in_zone = True
                            elif highs[k] < body_line * (1 - self.rel_tolerance * 1.5):
                                in_zone = False

                            if closes[k] > wick_line:
                                broken = True
                                broken_t = times[k]
                                break

                    # Must have confirmed departure away from the peak to qualify as a key level
                    if not departed:
                        continue

                    status = MSNRStatus.BROKEN if broken else (MSNRStatus.FRESH if test_count == 0 else MSNRStatus.TESTED)
                    l_type = MSNRType.A_SHAPE
                    final_tests = test_count
                    final_wick = wick_line

                    # If broken upwards, check if it qualifies as RBS (Resistance Becomes Support)
                    if broken:
                        l_type = MSNRType.RBS
                        rbs_tests = 0
                        rbs_in_zone = False
                        rbs_broken = False
                        break_idx = list(times).index(broken_t) if broken_t in times else k
                        for m in range(break_idx + 1, n):
                            touching_rbs = lows[m] <= body_line * (1 + self.rel_tolerance)
                            if touching_rbs and not rbs_in_zone:
                                rbs_tests += 1
                                rbs_in_zone = True
                            elif lows[m] > body_line * (1 + self.rel_tolerance * 1.5):
                                rbs_in_zone = False

                            if closes[m] < body_line * (1 - self.rel_tolerance):
                                rbs_broken = True
                                break
                        status = MSNRStatus.BROKEN if rbs_broken else (MSNRStatus.FRESH if rbs_tests == 0 else MSNRStatus.TESTED)
                        final_tests = rbs_tests
                        # Support reaction zone sits at or slightly below body_line
                        max_zone = body_line * 0.0012
                        final_wick = max(body_line - max_zone, min(body_line, float(lows[break_idx])))

                    levels.append(MSNRLevel(
                        price=float(body_line),
                        wick_price=float(final_wick),
                        level_type=l_type,
                        status=status,
                        timestamp=times[i],
                        index=i,
                        test_count=final_tests,
                        broken_time=broken_t,
                        tf=tf
                    ))

            # V-Shape Support: Red candle followed immediately by Green candle at a valley
            elif prev_bear and curr_bull:
                valley_low = min(lows[i - 1], lows[i])
                left_low = min(lows[max(0, i - self.swing_window - 1):i - 1]) if i > 2 else valley_low + 1
                right_low = min(lows[i + 1:min(n, i + self.swing_window + 1)])

                if valley_low <= left_low and valley_low <= right_low:
                    body_line = min(opens[i], closes[i - 1])
                    wick_line = valley_low

                    departed = False
                    dep_threshold = body_line * (1 + dep_pct)
                    test_count = 0
                    in_zone = False
                    broken = False
                    broken_t = None

                    for k in range(i + 1, n):
                        if not departed:
                            if highs[k] >= dep_threshold:
                                departed = True
                        else:
                            # Genuine retest visit: price returns to the body junction after departure
                            touching = lows[k] <= body_line * (1 + self.rel_tolerance)
                            if touching and not in_zone:
                                test_count += 1
                                in_zone = True
                            elif lows[k] > body_line * (1 + self.rel_tolerance * 1.5):
                                in_zone = False

                            if closes[k] < wick_line:
                                broken = True
                                broken_t = times[k]
                                break

                    if not departed:
                        continue

                    status = MSNRStatus.BROKEN if broken else (MSNRStatus.FRESH if test_count == 0 else MSNRStatus.TESTED)
                    l_type = MSNRType.V_SHAPE
                    final_tests = test_count
                    final_wick = wick_line

                    # If broken downward, check if it qualifies as SBR (Support Becomes Resistance)
                    if broken:
                        l_type = MSNRType.SBR
                        sbr_tests = 0
                        sbr_in_zone = False
                        sbr_broken = False
                        break_idx = list(times).index(broken_t) if broken_t in times else k
                        for m in range(break_idx + 1, n):
                            touching_sbr = highs[m] >= body_line * (1 - self.rel_tolerance)
                            if touching_sbr and not sbr_in_zone:
                                sbr_tests += 1
                                sbr_in_zone = True
                            elif highs[m] < body_line * (1 - self.rel_tolerance * 1.5):
                                sbr_in_zone = False

                            if closes[m] > body_line * (1 + self.rel_tolerance):
                                sbr_broken = True
                                break
                        status = MSNRStatus.BROKEN if sbr_broken else (MSNRStatus.FRESH if sbr_tests == 0 else MSNRStatus.TESTED)
                        final_tests = sbr_tests
                        # Resistance reaction zone sits at or slightly above body_line
                        max_zone = body_line * 0.0012
                        final_wick = min(body_line + max_zone, max(body_line, float(highs[break_idx])))

                    levels.append(MSNRLevel(
                        price=float(body_line),
                        wick_price=float(final_wick),
                        level_type=l_type,
                        status=status,
                        timestamp=times[i],
                        index=i,
                        test_count=final_tests,
                        broken_time=broken_t,
                        tf=tf
                    ))

        # Deduplicate clustered levels of same type within relative tolerance
        return self._deduplicate_levels(levels)

    def _deduplicate_levels(self, levels: List[MSNRLevel]) -> List[MSNRLevel]:
        if not levels:
            return []

        def level_priority(l: MSNRLevel):
            is_unbroken = 1 if l.status != MSNRStatus.BROKEN else 0
            is_fresh = 1 if l.status == MSNRStatus.FRESH else 0
            is_res = l.level_type in (MSNRType.A_SHAPE, MSNRType.SBR)
            extreme_score = l.wick_price if is_res else -l.wick_price
            return (is_unbroken, is_fresh, extreme_score, l.index)

        sorted_lvls = sorted(levels, key=level_priority, reverse=True)
        unique: List[MSNRLevel] = []

        for lvl in sorted_lvls:
            is_dupe = any(
                abs(lvl.price - u.price) / max(lvl.price, 1) < self.rel_tolerance
                and lvl.level_type == u.level_type
                for u in unique
            )
            if not is_dupe:
                unique.append(lvl)

        return sorted(unique, key=lambda l: l.index)

