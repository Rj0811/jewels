"""
Data Resampling & Anti-Lookahead Alignment Engine for ICT / SMC Quant Trading.

Provides:
- Standardized OHLCV validation
- Non-peeking multi-timeframe candle aggregation (1m/5m -> 15m, 1h, 4h, 1d)
- Point-In-Time (PIT) HTF-to-LTF alignment preventing lookahead bias.
"""

from typing import Dict, List, Optional, Union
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
