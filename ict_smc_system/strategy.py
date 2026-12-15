"""
Top-Down Multi-Timeframe Strategy Logic for ICT / SMC Institutional Order Flow.

Implements:
1. Macro Bias determination from Higher Timeframe (HTF: 1H / 4H)
2. Dealing Range Equilibrium & Premium / Discount filtering
3. HTF POI (Order Block / Fair Value Gap) interaction verification
4. Localized Lower Timeframe (LTF: 1m / 5m) Market Structure Shift (MSS) trigger
5. Rule-based signal generation with dynamic Stop Loss and Take Profit targets
"""

from dataclasses import dataclass
from collections import Counter
from typing import Dict, List, Optional, Tuple, Any
import numpy as np
import pandas as pd

from .data_engine import DataEngine, DailyNarrativeEngine, DailyNarrative
from .msnr import MSNREngine, MSNRStatus, MSNRType, MSNRLevel
from .patterns import (
    DealingRange,
    Direction,
    FVG,
    LiquidityPool,
    MSS,
    OrderBlock,
    SMCPatternEngine,
    SwingPoint,
    SwingType,
    ManipulationSD,
)


@dataclass
class TradeSignal:
    timestamp: pd.Timestamp
    signal_type: str  # 'BUY' or 'SELL'
    entry_price: float
    stop_loss: float
    take_profit: float
    risk_reward: float
    htf_bias: str
    htf_zone: str
    htf_poi_id: str
    ltf_trigger_id: str
    rationale: str


class MTFICTStrategy:
    """
    Modular Top-Down Multi-Timeframe Strategy Engine.
    Executes SMC/ICT algorithmic order flow confirmation across HTF and LTF.
    """

    INSTITUTIONAL_KILLZONES = {1, 2, 7, 8, 9, 10, 12, 13, 14, 15, 16, 17, 18}

    def __init__(
        self,
        htf_timeframe: str = "1h",
        ltf_timeframe: str = "5m",
        min_risk_reward: float = 2.0,
        max_risk_reward: float = 5.0,
        enforce_discount_premium: bool = True,
        enforce_killzones: bool = False,
        enforce_macro_bias: bool = True,
        pattern_engine: Optional[SMCPatternEngine] = None,
        msnr_engine: Optional[MSNREngine] = None,
        max_stop_atr: float = 2.0,
        trigger_mode: str = 'reversal'
    ):
        if trigger_mode not in ('reversal', 'continuation') or max_stop_atr <= 0:
            raise ValueError('Invalid trigger mode or stop ATR limit')
        self.trigger_mode = trigger_mode
        self.max_stop_atr = max_stop_atr
        self.htf_timeframe = htf_timeframe
        self.ltf_timeframe = ltf_timeframe
        self.min_risk_reward = min_risk_reward
        self.max_risk_reward = max_risk_reward
        self.enforce_discount_premium = enforce_discount_premium
        self.enforce_killzones = enforce_killzones
        self.enforce_macro_bias = enforce_macro_bias
        self.engine = pattern_engine or SMCPatternEngine(
            swing_left_bars=3,
            swing_right_bars=3,
            displacement_threshold=1.2,
            fvg_min_gap_pct=0.00015
        )
        self.msnr_engine = msnr_engine or MSNREngine(swing_window=2, rel_tolerance=0.0010)

    def determine_macro_bias(
        self,
        htf_df: pd.DataFrame,
        swings: List[SwingPoint],
        mss_events: List[MSS]
    ) -> Tuple[str, Optional[DealingRange]]:
        """
        Determines the directional HTF macro bias:
        - Recent MSS direction
        - Trend of Higher Highs / Higher Lows vs Lower Highs / Lower Lows
        """
        if not swings:
            return "NEUTRAL", None

        # 1. Check recent MSS
        if mss_events:
            last_mss = mss_events[-1]
            bias = "BULLISH" if last_mss.direction == Direction.BULLISH else "BEARISH"
        else:
            # Fallback to swing sequence
            highs = [s.price for s in swings if s.type == SwingType.HIGH]
            lows = [s.price for s in swings if s.type == SwingType.LOW]
            if len(highs) >= 2 and len(lows) >= 2:
                if highs[-1] > highs[-2] and lows[-1] > lows[-2]:
                    bias = "BULLISH"
                elif highs[-1] < highs[-2] and lows[-1] < lows[-2]:
                    bias = "BEARISH"
                else:
                    bias = "NEUTRAL"
            else:
                bias = "NEUTRAL"

        dealing_range = self.engine.calculate_dealing_range(swings, htf_df, mss_events)
        return bias, dealing_range

    def get_active_htf_pois(
        self,
        htf_obs: List[OrderBlock],
        htf_fvgs: List[FVG],
        htf_msnr: List[MSNRLevel],
        manip_sd: Optional[ManipulationSD],
        current_time: pd.Timestamp
    ) -> List[Dict]:
        """
        Collects all HTF Order Blocks, FVGs, MSNR Levels, and SD Sweet Spots that were formed
        prior to current_time and remain unmitigated up to current_time.
        """
        pois = []

        # 1. Order Blocks
        for ob in htf_obs:
            if (ob.confirmed_time or ob.candle_time) <= current_time and (ob.invalidated_time is None or ob.invalidated_time > current_time):
                if not ob.mitigated or (ob.mitigated_time and ob.mitigated_time >= current_time):
                    pois.append({
                        'type': 'OB',
                        'id': ob.id,
                        'direction': ob.direction,
                        'top': ob.top,
                        'bottom': ob.bottom,
                        'created_time': ob.candle_time
                    })

        # 2. FVGs
        for fvg in htf_fvgs:
            if fvg.created_time <= current_time and (fvg.invalidated_time is None or fvg.invalidated_time > current_time):
                if not fvg.mitigated or (fvg.mitigated_time and fvg.mitigated_time >= current_time):
                    pois.append({
                        'type': 'FVG',
                        'id': fvg.id,
                        'direction': fvg.direction,
                        'top': fvg.top,
                        'bottom': fvg.bottom,
                        'created_time': fvg.created_time
                    })

        # 3. MSNR Key Levels (Fresh V-Support, A-Resistance, QML, RBS, SBR)
        for ml in htf_msnr:
            if ml.timestamp <= current_time and ml.status != MSNRStatus.BROKEN:
                p = float(ml.price)
                wp = float(ml.wick_price)
                lo = min(p, wp)
                hi = max(p, wp)
                if abs(hi - lo) / max(p, 1.0) < 0.0006:
                    lo = p * 0.9994
                    hi = p * 1.0006
                dir_enum = Direction.BEARISH if ml.direction == "bearish" else Direction.BULLISH
                pois.append({
                    'type': f'MSNR_{ml.level_type.value}',
                    'id': f'MSNR_{ml.level_type.value}_{ml.index}',
                    'direction': dir_enum,
                    'top': hi,
                    'bottom': lo,
                    'created_time': ml.timestamp
                })

        # 4. Standard Deviation Sweet Spot (-2.0 to -2.5 SD)
        if manip_sd and manip_sd.levels:
            lvls = manip_sd.levels
            sd_lo = min(lvls["-2"], lvls["-2.5"])
            sd_hi = max(lvls["-2"], lvls["-2.5"])
            rev_dir = Direction.BULLISH if manip_sd.direction == "bearish" else Direction.BEARISH
            pois.append({
                'type': 'SD_SWEET_SPOT',
                'id': f'SD_REV_{manip_sd.direction.upper()}',
                'direction': rev_dir,
                'top': sd_hi,
                'bottom': sd_lo,
                'created_time': manip_sd.leg_start_time
            })

        return pois

    def generate_signals(
        self,
        ltf_df: pd.DataFrame,
        htf_df: pd.DataFrame
    ) -> pd.DataFrame:
        """
        Executes point-in-time Top-Down analysis and outputs a comprehensive
        DataFrame with indicators, state variables, and execution signals.
        """
        self.diagnostics = Counter()
        d = self.diagnostics
        ltf_clean = DataEngine.validate_ohlcv(ltf_df)
        htf_clean = DataEngine.validate_ohlcv(htf_df)

        # HTF structures are computed from each completed prefix below. Several
        # detectors classify mitigation/sweeps by scanning subsequent bars; using
        # full-history objects here would leak future state into historical signals.

        # LTF MSS is evaluated sequentially by detect_mss: swings carry their
        # confirmation index, and only swings confirmed before a break candle can
        # trigger it. Do not precompute LTF FVG/OB state here: those detectors
        # annotate objects with later-bar mitigation, and the strategy does not
        # consume LTF OBs. Keeping unused full-history objects invites lookahead.
        ltf_swings = self.engine.detect_swings(ltf_clean)
        ltf_mss = self.engine.detect_mss(ltf_clean, ltf_swings)
        ltf_atr = self.engine.compute_atr(ltf_clean)

        # MSS timestamps are the event candle close; the event is only emitted
        # after its candle's OHLC and displacement are fully known.
        ltf_mss_by_time = {m.timestamp: m for m in ltf_mss if m.displaced and m.event_type == ('CHoCH' if self.trigger_mode == 'reversal' else 'BOS')}

        d['structure_events'] = len(ltf_mss)
        d['displaced_choch'] = sum(m.displaced and m.event_type == 'CHoCH' for m in ltf_mss)
        d['selected_triggers'] = len(ltf_mss_by_time)
        # Initialize result columns
        n_ltf = len(ltf_clean)
        signals: List[Optional[TradeSignal]] = [None] * n_ltf

        htf_bias_col = ["NEUTRAL"] * n_ltf
        htf_zone_col = ["EQUILIBRIUM"] * n_ltf
        htf_poi_tapped_col = [False] * n_ltf
        htf_poi_id_col = [""] * n_ltf
        ltf_mss_col = ["NONE"] * n_ltf
        signal_action_col = ["HOLD"] * n_ltf
        entry_price_col = [np.nan] * n_ltf
        stop_loss_col = [np.nan] * n_ltf
        take_profit_col = [np.nan] * n_ltf
        rr_col = [np.nan] * n_ltf

        # State tracking for POI tap persistence
        active_long_poi: Optional[Dict] = None
        long_poi_tap_time: Optional[pd.Timestamp] = None
        active_short_poi: Optional[Dict] = None
        short_poi_tap_time: Optional[pd.Timestamp] = None

        # Caching HTF calculations across LTF iterations
        last_htf_count = -1
        macro_bias = "NEUTRAL"
        dealing_range: Optional[DealingRange] = None
        active_pois: List[Dict] = []
        htf_index_values = htf_clean.index.values

        # Point-in-time iteration over each LTF candle
        for i in range(n_ltf):
            d['bars'] += 1
            if i and i % 2000 == 0:
                print(f'Replay progress: {i}/{n_ltf}, {dict(d)}', flush=True)
            t = ltf_clean.index[i]
            curr_c = ltf_clean['close'].iloc[i]
            curr_h = ltf_clean['high'].iloc[i]
            curr_l = ltf_clean['low'].iloc[i]

            # Find latest completed HTF candle (strictly non-peeking) via fast searchsorted
            htf_count = int(np.searchsorted(htf_index_values, t.to_datetime64(), side='right'))
            if htf_count < 10:
                d['warmup'] += 1
                continue

            # Update HTF macro bias & active POIs only when HTF candle completes
            if htf_count != last_htf_count:
                last_htf_count = htf_count
                prior_htf = htf_clean.iloc[:htf_count]
                # Build every HTF detector input from the completed prefix. This
                # prevents future FVG/MSS triggers from creating historical OBs and
                # prevents later sweeps/mitigations from changing earlier POI state.
                active_htf_swings = self.engine.detect_swings(prior_htf)
                active_htf_mss = self.engine.detect_mss(prior_htf, active_htf_swings)
                active_htf_fvgs = self.engine.detect_fvgs(prior_htf)
                active_htf_obs = self.engine.detect_order_blocks(
                    prior_htf, active_htf_mss, active_htf_fvgs
                )
                active_htf_pools = self.engine.detect_liquidity_pools(
                    prior_htf, active_htf_swings
                )
                macro_bias, dealing_range = self.determine_macro_bias(
                    prior_htf, active_htf_swings, active_htf_mss
                )
                active_htf_msnr = self.msnr_engine.detect_msnr_levels(
                    prior_htf, tf=self.htf_timeframe
                )
                active_htf_sd = self.engine.detect_manipulation_sd(
                    prior_htf, active_htf_swings, mss_events=active_htf_mss
                )
                active_pois = self.get_active_htf_pois(
                    active_htf_obs, active_htf_fvgs, active_htf_msnr, active_htf_sd, t
                )

            htf_bias_col[i] = macro_bias

            # Classify dealing range zone
            if dealing_range:
                zone = dealing_range.classify_zone(curr_c)
                htf_zone_col[i] = zone
            else:
                zone = "EQUILIBRIUM"
                htf_zone_col[i] = zone

            # Check if current candle taps an HTF POI
            tapped_poi = None
            # Evaluate both directions independently; choose the newest overlapping zone.
            overlaps = [p for p in active_pois if curr_l <= p['top'] and curr_h >= p['bottom']]
            for direction in (Direction.BULLISH, Direction.BEARISH):
                candidates = [p for p in overlaps if p['direction'] == direction and
                              (curr_c >= p['bottom'] if direction == Direction.BULLISH else curr_c <= p['top'])]
                if not candidates:
                    continue
                poi = max(candidates, key=lambda p: (p['created_time'], p['id']))
                if direction == Direction.BULLISH:
                    active_long_poi = poi
                    long_poi_tap_time = t
                else:
                    active_short_poi = poi
                    short_poi_tap_time = t
                tapped_poi = poi

            if tapped_poi:
                d['poi_tap_bars'] += 1
                htf_poi_tapped_col[i] = True
                htf_poi_id_col[i] = tapped_poi['id']
            elif active_long_poi:
                htf_poi_id_col[i] = f"ENGAGED_{active_long_poi['id']}"
            elif active_short_poi:
                htf_poi_id_col[i] = f"ENGAGED_{active_short_poi['id']}"

            if active_long_poi and curr_c < active_long_poi["bottom"]:
                active_long_poi = None
            if active_short_poi and curr_c > active_short_poi["top"]:
                active_short_poi = None

            # Decay engaged POI if too much time has elapsed without LTF confirmation (e.g. 15 LTF bars)
            max_wait_bars = 15
            if active_long_poi and long_poi_tap_time:
                bars_since = i - ltf_clean.index.get_loc(long_poi_tap_time)
                if bars_since > max_wait_bars:
                    active_long_poi = None

            if active_short_poi and short_poi_tap_time:
                bars_since = i - ltf_clean.index.get_loc(short_poi_tap_time)
                if bars_since > max_wait_bars:
                    active_short_poi = None

            # 4. Check for localized LTF MSS trigger
            if t in ltf_mss_by_time:
                d['eligible_trigger'] += 1
                m = ltf_mss_by_time[t]
                ltf_mss_col[i] = m.direction.value

                # Optional Killzone gate
                if self.enforce_killzones and t.hour not in self.INSTITUTIONAL_KILLZONES:
                    d['reject_killzone'] += 1
                    continue

                # ── LONG TRIGGER ──
                # Macro bias alignment check
                valid_long_bias = True
                if self.enforce_macro_bias and active_long_poi:
                    poi_id = str(active_long_poi.get('id', ''))
                    valid_long_bias = (macro_bias == "BULLISH")

                # Dealing range discount check: Buy in Discount, never in Premium
                valid_long_zone = True
                if self.enforce_discount_premium:
                    valid_long_zone = (zone in ["DISCOUNT", "DEEP_DISCOUNT", "EQUILIBRIUM"])

                if m.direction == Direction.BULLISH:
                    if active_long_poi is None:
                        d['reject_no_poi'] += 1
                    elif not valid_long_bias:
                        d['reject_macro_bias'] += 1
                    elif not valid_long_zone:
                        d['reject_zone'] += 1
                if m.direction == Direction.BULLISH and active_long_poi is not None and valid_long_bias and valid_long_zone:
                    # Strict Scalp Invalidation SL: Anchored to micro manipulation sweep low + ATR buffer
                    curr_atr = float(ltf_atr.iloc[i]) if not np.isnan(ltf_atr.iloc[i]) else (curr_c * 0.001)
                    min_stop = max(curr_atr * 0.45, curr_c * 0.0004)
                    max_stop = min(max(min_stop * 1.5, curr_atr * self.max_stop_atr), curr_c * 0.012)

                    micro_low = float(ltf_clean['low'].iloc[max(0, i - 6):i + 1].min())
                    candidate_sl = micro_low - (curr_atr * 0.25)
                    risk = curr_c - candidate_sl
                    if risk < min_stop:
                        candidate_sl = curr_c - min_stop
                    elif risk > max_stop:
                        d['reject_stop_width'] += 1
                        continue

                    sl = candidate_sl
                    entry = curr_c
                    risk = entry - sl

                    if risk > 0:
                        # Target: Nearest HTF Buy-Side Liquidity (BSL) or default 1:3 RR
                        bsl_pools = [p for p in active_htf_pools if p.type == 'BSL' and p.price > entry and p.timestamp <= t and (not p.swept or (p.swept_time is not None and p.swept_time > t))]
                        if bsl_pools:
                            tp = min(p.price for p in bsl_pools)
                        elif dealing_range and dealing_range.swing_high > entry:
                            tp = dealing_range.swing_high
                        else:
                            tp = entry + (risk * 3.0)

                        reward = tp - entry
                        rr = reward / risk

                        if rr > self.max_risk_reward:
                            tp = entry + (risk * self.max_risk_reward)
                            reward = tp - entry
                            rr = self.max_risk_reward

                        if rr < self.min_risk_reward:
                            d['reject_rr'] += 1
                        if rr >= self.min_risk_reward:
                            d['signals'] += 1
                            signal = TradeSignal(
                                timestamp=t,
                                signal_type='BUY',
                                entry_price=entry,
                                stop_loss=sl,
                                take_profit=tp,
                                risk_reward=round(rr, 2),
                                htf_bias=macro_bias,
                                htf_zone=zone,
                                htf_poi_id=active_long_poi['id'],
                                ltf_trigger_id=f"LTF_BULL_MSS_{i}",
                                rationale=f"HTF {macro_bias} Bias in {zone} zone -> Tapped {active_long_poi['id']} -> LTF Bullish MSS confirmation"
                            )
                            signals[i] = signal
                            signal_action_col[i] = 'BUY'
                            entry_price_col[i] = entry
                            stop_loss_col[i] = sl
                            take_profit_col[i] = tp
                            rr_col[i] = round(rr, 2)
                            # Reset POI once triggered
                            active_long_poi = None

                # ── SHORT TRIGGER ──
                # Macro bias alignment check
                valid_short_bias = True
                if self.enforce_macro_bias and active_short_poi:
                    poi_id = str(active_short_poi.get('id', ''))
                    valid_short_bias = (macro_bias == "BEARISH")

                # Dealing range premium check: Sell in Premium, never in Discount
                valid_short_zone = True
                if self.enforce_discount_premium:
                    valid_short_zone = (zone in ["PREMIUM", "DEEP_PREMIUM", "EQUILIBRIUM"])

                if m.direction == Direction.BEARISH:
                    if active_short_poi is None:
                        d['reject_no_poi'] += 1
                    elif not valid_short_bias:
                        d['reject_macro_bias'] += 1
                    elif not valid_short_zone:
                        d['reject_zone'] += 1
                if m.direction == Direction.BEARISH and active_short_poi is not None and valid_short_bias and valid_short_zone:
                    # Strict Scalp Invalidation SL: Anchored to micro manipulation sweep high + ATR buffer
                    curr_atr = float(ltf_atr.iloc[i]) if not np.isnan(ltf_atr.iloc[i]) else (curr_c * 0.001)
                    min_stop = max(curr_atr * 0.45, curr_c * 0.0004)
                    max_stop = min(max(min_stop * 1.5, curr_atr * self.max_stop_atr), curr_c * 0.012)

                    micro_high = float(ltf_clean['high'].iloc[max(0, i - 6):i + 1].max())
                    candidate_sl = micro_high + (curr_atr * 0.25)
                    risk = candidate_sl - curr_c
                    if risk < min_stop:
                        candidate_sl = curr_c + min_stop
                    elif risk > max_stop:
                        d['reject_stop_width'] += 1
                        continue

                    sl = candidate_sl
                    entry = curr_c
                    risk = sl - entry

                    if risk > 0:
                        # Target: Nearest HTF Sell-Side Liquidity (SSL) or default 1:3 RR
                        ssl_pools = [p for p in active_htf_pools if p.type == 'SSL' and p.price < entry and p.timestamp <= t and (not p.swept or (p.swept_time is not None and p.swept_time > t))]
                        if ssl_pools:
                            tp = max(p.price for p in ssl_pools)
                        elif dealing_range and dealing_range.swing_low < entry:
                            tp = dealing_range.swing_low
                        else:
                            tp = entry - (risk * 3.0)

                        reward = entry - tp
                        rr = reward / risk

                        if rr > self.max_risk_reward:
                            tp = entry - (risk * self.max_risk_reward)
                            reward = entry - tp
                            rr = self.max_risk_reward

                        if rr < self.min_risk_reward:
                            d['reject_rr'] += 1
                        if rr >= self.min_risk_reward:
                            d['signals'] += 1
                            signal = TradeSignal(
                                timestamp=t,
                                signal_type='SELL',
                                entry_price=entry,
                                stop_loss=sl,
                                take_profit=tp,
                                risk_reward=round(rr, 2),
                                htf_bias=macro_bias,
                                htf_zone=zone,
                                htf_poi_id=active_short_poi['id'],
                                ltf_trigger_id=f"LTF_BEAR_MSS_{i}",
                                rationale=f"HTF {macro_bias} Bias in {zone} zone -> Tapped {active_short_poi['id']} -> LTF Bearish MSS confirmation"
                            )
                            signals[i] = signal
                            signal_action_col[i] = 'SELL'
                            entry_price_col[i] = entry
                            stop_loss_col[i] = sl
                            take_profit_col[i] = tp
                            rr_col[i] = round(rr, 2)
                            active_short_poi = None

        # Build output dataframe
        df_out = ltf_clean.copy()
        df_out['htf_bias'] = htf_bias_col
        df_out['htf_zone'] = htf_zone_col
        df_out['htf_poi_tapped'] = htf_poi_tapped_col
        df_out['htf_active_poi'] = htf_poi_id_col
        df_out['ltf_mss'] = ltf_mss_col
        df_out['signal'] = signal_action_col
        df_out['entry_price'] = entry_price_col
        df_out['stop_loss'] = stop_loss_col
        df_out['take_profit'] = take_profit_col
        df_out['risk_reward'] = rr_col

        return df_out
