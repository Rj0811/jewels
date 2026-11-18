"""
Data Resampling & Anti-Lookahead Alignment Engine for ICT / SMC Quant Trading.

Provides:
- Standardized OHLCV validation
- Non-peeking multi-timeframe candle aggregation (1m/5m -> 15m, 1h, 4h, 1d)
- Point-In-Time (PIT) HTF-to-LTF alignment preventing lookahead bias.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Union, Tuple
import datetime
import numpy as np
import pandas as pd


class DataEngine:
    """
    Engine responsible for resampling granular candlestick data into higher
    timeframes and aligning them point-in-time without future lookahead bias.
    """

    SUPPORTED_AGGREGATIONS = {
        'open': 'first',
        'high': 'max',
        'low': 'min',
        'close': 'last',
        'volume': 'sum'
    }

    # Standard Pandas offset aliases
    TF_OFFSETS = {
        '1m': '1min',
        '3m': '3min',
        '5m': '5min',
        '15m': '15min',
        '30m': '30min',
        '1h': '1h',
        '2h': '2h',
        '4h': '4h',
        '1d': '1D'
    }

    @staticmethod
    def validate_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
        """
        Validates and standardizes OHLCV DataFrame format.
        Ensures datetime index and lowercase columns: open, high, low, close, volume.
        """
        data = df.copy()

        # Handle datetime column if not already the index
        if not isinstance(data.index, pd.DatetimeIndex):
            dt_col = None
            for col in ['datetime', 'timestamp', 'time', 'date']:
                if col in data.columns:
                    dt_col = col
                    break
                elif col.upper() in data.columns:
                    dt_col = col.upper()
                    break

            if dt_col is not None:
                data[dt_col] = pd.to_datetime(data[dt_col], utc=True)
                data.set_index(dt_col, inplace=True)
            else:
                raise ValueError("DataFrame must have a DatetimeIndex or a timestamp/datetime column.")

        # Ensure index is sorted and tz-aware or consistent
        data.sort_index(inplace=True)

        # Standardize column names to lowercase
        data.columns = [str(c).lower() for c in data.columns]

        required_cols = ['open', 'high', 'low', 'close']
        for col in required_cols:
            if col not in data.columns:
                raise ValueError(f"Missing required price column: {col}")

        if 'volume' not in data.columns:
            data['volume'] = 0.0

        # Cast to float64
        for col in ['open', 'high', 'low', 'close', 'volume']:
            data[col] = data[col].astype(np.float64)

        return data[['open', 'high', 'low', 'close', 'volume']]

    @classmethod
    def resample_candles(
        cls,
        df: pd.DataFrame,
        timeframe: str,
        closed: str = 'left',
        label: str = 'left'
    ) -> pd.DataFrame:
        """
        Resamples a lower timeframe DataFrame to a higher timeframe.

        Parameters:
        -----------
        df : pd.DataFrame
            Standardized lower-timeframe OHLCV data.
        timeframe : str
            Target timeframe string (e.g. '15m', '1h', '4h', '1d').
        closed : str
            Interval edge closure ('left' standard for exchange bars).
        label : str
            Bar timestamp label ('left' marks the bar open time).

        Returns:
        --------
        pd.DataFrame
            Aggregated OHLCV DataFrame with bar open and close timestamps.
        """
        clean_df = cls.validate_ohlcv(df)
        offset = cls.TF_OFFSETS.get(timeframe.lower(), timeframe)

        resampled = clean_df.resample(offset, closed=closed, label=label).agg(cls.SUPPORTED_AGGREGATIONS)
        resampled.dropna(subset=['open', 'high', 'low', 'close'], inplace=True)

        # Calculate exact candle close time (bar completion time)
        # For a bar labeled at T with offset delta, it completes at T + delta
        freq_delta = pd.to_timedelta(offset)
        resampled['bar_open_time'] = resampled.index
        resampled['bar_close_time'] = resampled.index + freq_delta

        return resampled

    @classmethod
    def generate_mtf_dataset(
        cls,
        ltf_df: pd.DataFrame,
        timeframes: List[str]
    ) -> Dict[str, pd.DataFrame]:
        """
        Builds a dictionary of resampled dataframes for each requested timeframe.
        """
        clean_df = cls.validate_ohlcv(ltf_df)
        mtf_data = {}

        for tf in timeframes:
            mtf_data[tf] = cls.resample_candles(clean_df, tf)

        return mtf_data

    @classmethod
    def align_htf_to_ltf(
        cls,
        ltf_df: pd.DataFrame,
        htf_df: pd.DataFrame,
        htf_prefix: str = "htf"
    ) -> pd.DataFrame:
        """
        Point-In-Time (PIT) Anti-Lookahead Alignment:
        Merges Higher Timeframe (HTF) bar data into Lower Timeframe (LTF) timestamps
        ensuring that at any LTF timestamp t, only HTF bars whose `bar_close_time <= t`
        are visible.

        This strictly prevents forward-peeking lookahead bias during backtesting.

        Parameters:
        -----------
        ltf_df : pd.DataFrame
            Lower timeframe data (e.g. 5-minute candles).
        htf_df : pd.DataFrame
            Higher timeframe data with calculated indicators or raw OHLCV.
            Must have `bar_close_time` column or index representing completion.
        htf_prefix : str
            Prefix to append to merged HTF columns.

        Returns:
        --------
        pd.DataFrame
            Aligned dataframe indexed by LTF timestamps with non-lagging, non-peeking HTF features.
        """
        clean_ltf = cls.validate_ohlcv(ltf_df).copy()
        clean_htf = htf_df.copy()

        # Ensure datetime index is sorted
        clean_ltf['ltf_time'] = clean_ltf.index
        clean_htf['htf_close_time'] = clean_htf.get('bar_close_time', clean_htf.index)

        # Rename HTF columns with prefix to avoid collision
        htf_cols = [c for c in clean_htf.columns if c not in ['htf_close_time']]
        renamed_htf = clean_htf.rename(columns={c: f"{htf_prefix}_{c}" for c in htf_cols})

        # As-of merge: For each LTF time, find the latest HTF candle that has already completed
        aligned = pd.merge_asof(
            clean_ltf.sort_values('ltf_time'),
            renamed_htf.sort_values('htf_close_time'),
            left_on='ltf_time',
            right_on='htf_close_time',
            direction='backward'
        )

        aligned.set_index('ltf_time', inplace=True)
        aligned.index.name = clean_ltf.index.name or 'datetime'
        return aligned


@dataclass
class DailyNarrative:
    """Institutional Daily Order Flow Narrative & Reference Price Anchors."""
    timestamp: pd.Timestamp
    pdh: float                             # Previous Day High
    pdl: float                             # Previous Day Low
    pd_close: float                        # Previous Day Close
    pwh: Optional[float] = None            # Previous Week High
    pwl: Optional[float] = None            # Previous Week Low
    midnight_open: Optional[float] = None  # NY / UTC Midnight Open
    ny_830_open: Optional[float] = None    # 08:30 EST Open (13:30 UTC)
    asian_high: Optional[float] = None     # Asian Range High (00:00 - 04:00 UTC)
    asian_low: Optional[float] = None      # Asian Range Low (00:00 - 04:00 UTC)
    asian_eq: Optional[float] = None       # Asian Equilibrium (50%)
    asian_sd_levels: Dict[str, float] = field(default_factory=dict)
    cbdr_high: Optional[float] = None      # CBDR (14:00 - 20:00 EST / 19:00 - 01:00 UTC)
    cbdr_low: Optional[float] = None
    draw_on_liquidity: str = "NEUTRAL"     # Primary DOL: BSL (targeting PDH/EQH) or SSL (targeting PDL/EQL)


class DailyNarrativeEngine:
    """
    Computes Point-In-Time Institutional Daily Bias, Draw on Liquidity (DOL),
    Reference Opens (Midnight & 8:30 AM), and Asian Range Judas Swing Standard Deviation.
    """

    @classmethod
    def compute_narrative(
        cls,
        df: pd.DataFrame,
        current_time: Optional[pd.Timestamp] = None
    ) -> Optional[DailyNarrative]:
        """
        Calculates institutional daily reference levels up to current_time (non-peeking).
        """
        if df is None or len(df) < 5:
            return None

        clean_df = DataEngine.validate_ohlcv(df)
        t = current_time or clean_df.index[-1]
        prior_df = clean_df[clean_df.index <= t]
        if len(prior_df) < 5:
            return None

        # Convert index to UTC for standardized session boundary calculations
        idx_utc = prior_df.index.tz_convert("UTC") if prior_df.index.tz is not None else prior_df.index.tz_localize("UTC")
        prior_utc = prior_df.copy()
        prior_utc.index = idx_utc

        current_dt = idx_utc[-1]
        current_date = current_dt.date()

        # 1. Previous Day High / Low / Close (strictly before current_date)
        hist_days = prior_utc[prior_utc.index.date < current_date]
        if hist_days.empty:
            # Fallback if within first day
            pdh = float(prior_utc['high'].max())
            pdl = float(prior_utc['low'].min())
            pd_close = float(prior_utc['close'].iloc[0])
        else:
            last_date = hist_days.index.date[-1]
            last_day_df = hist_days[hist_days.index.date == last_date]
            pdh = float(last_day_df['high'].max())
            pdl = float(last_day_df['low'].min())
            pd_close = float(last_day_df['close'].iloc[-1])

        # 2. Previous Week High / Low
        pwh = None
        pwl = None
        current_week = current_dt.isocalendar()[1]
        hist_weeks = prior_utc[prior_utc.index.isocalendar().week < current_week]
        if not hist_weeks.empty:
            last_week_num = hist_weeks.index.isocalendar().week.iloc[-1]
            last_week_df = hist_weeks[hist_weeks.index.isocalendar().week == last_week_num]
            pwh = float(last_week_df['high'].max())
            pwl = float(last_week_df['low'].min())

        # 3. Today's Candles
        today_df = prior_utc[prior_utc.index.date == current_date]
        midnight_open = float(today_df['open'].iloc[0]) if not today_df.empty else None

        # 08:30 NY Open (13:30 UTC / 12:30 during daylight savings - approximate at 13:30 UTC)
        ny_830_bars = today_df[(today_df.index.hour == 13) & (today_df.index.minute >= 30)]
        ny_830_open = float(ny_830_bars['open'].iloc[0]) if not ny_830_bars.empty else None

        # 4. Asian Range (00:00 - 04:00 UTC)
        asian_bars = today_df[today_df.index.hour < 4]
        asian_high = None
        asian_low = None
        asian_eq = None
        asian_sd: Dict[str, float] = {}

        if not asian_bars.empty and len(asian_bars) >= 2:
            asian_high = float(asian_bars['high'].max())
            asian_low = float(asian_bars['low'].min())
            asian_eq = (asian_high + asian_low) / 2.0
            span = asian_high - asian_low

            if span > 0:
                for mult in (1.0, 1.5, 2.0, 2.5):
                    asian_sd[f"+{mult:g}"] = round(asian_high + mult * span, 4)
                    asian_sd[f"-{mult:g}"] = round(asian_low - mult * span, 4)

        # 5. CBDR (Central Bank Dealers Range: 19:00 - 01:00 UTC)
        cbdr_high = None
        cbdr_low = None
        # Check last 8 hours for 19:00 - 01:00 window
        cbdr_bars = prior_utc[(prior_utc.index >= (current_dt - pd.Timedelta(hours=10))) &
                              ((prior_utc.index.hour >= 19) | (prior_utc.index.hour < 1))]
        if not cbdr_bars.empty and len(cbdr_bars) >= 3:
            cbdr_high = float(cbdr_bars['high'].max())
            cbdr_low = float(cbdr_bars['low'].min())

        # 6. Primary Draw on Liquidity (DOL)
        curr_price = float(prior_utc['close'].iloc[-1])
        if pdh > curr_price and abs(pdh - curr_price) < abs(curr_price - pdl):
            dol = f"BSL (Targeting PDH {pdh:.2f})"
        elif pdl < curr_price and abs(curr_price - pdl) <= abs(pdh - curr_price):
            dol = f"SSL (Targeting PDL {pdl:.2f})"
        elif curr_price >= pdh:
            dol = "BSL Swept (Reversal / Extension)"
        elif curr_price <= pdl:
            dol = "SSL Swept (Reversal / Extension)"
        else:
            dol = "NEUTRAL (Inside Dealing Range)"

        return DailyNarrative(
            timestamp=t,
            pdh=pdh,
            pdl=pdl,
            pd_close=pd_close,
            pwh=pwh,
            pwl=pwl,
            midnight_open=midnight_open,
            ny_830_open=ny_830_open,
            asian_high=asian_high,
            asian_low=asian_low,
            asian_eq=asian_eq,
            asian_sd_levels=asian_sd,
            cbdr_high=cbdr_high,
            cbdr_low=cbdr_low,
            draw_on_liquidity=dol
        )
