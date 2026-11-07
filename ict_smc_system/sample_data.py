"""
Institutional Market Structure Data Generator & Utility.

Generates realistic OHLCV candlestick data exhibiting:
- Structural trends (Higher Highs / Higher Lows, Lower Highs / Lower Lows)
- Accumulation, Manipulation (Judas Swing / Liquidity Sweep), and Distribution (AMD)
- Impulsive displacements leaving Fair Value Gaps (FVG) and Order Blocks (OB)
- Pullbacks into OTE (Optimal Trade Entry) zones
"""

from typing import Optional
import numpy as np
import pandas as pd


def generate_synthetic_ict_data(
    n_bars: int = 2500,
    start_price: float = 2500.0,
    timeframe_minutes: int = 5,
    seed: int = 42
) -> pd.DataFrame:
    """
    Generates realistic institutional price data with defined SMC regimes:
    1. Asian Range Consolidation (Accumulation)
    2. London Open Liquidity Sweep (Judas Swing)
    3. New York Session Impulsive Displacement (Distribution)
    4. Retracement into Fair Value Gaps
    """
    np.random.seed(seed)
    timestamps = pd.date_range(
        start="2026-01-01 00:00:00",
        periods=n_bars,
        freq=f"{timeframe_minutes}min",
        tz="UTC"
    )

    prices = np.zeros(n_bars)
    prices[0] = start_price

    # Regime cycling: Accumulation (low vol), Manipulation (sharp counter-trend sweep), Distribution (strong trend)
    cycle_length = 288  # ~1 full day of 5m bars
    regime = 0  # 0: Accumulation, 1: Sweep, 2: Trend Displacement, 3: Retracement

    curr_p = start_price
    trend_dir = 1.0

    opens = np.zeros(n_bars)
    highs = np.zeros(n_bars)
    lows = np.zeros(n_bars)
    closes = np.zeros(n_bars)
    volumes = np.zeros(n_bars)

    for i in range(n_bars):
        pos_in_cycle = i % cycle_length

        if pos_in_cycle == 0:
            trend_dir = 1.0 if np.random.rand() > 0.45 else -1.0

        if pos_in_cycle < 70:
            # Accumulation: tight range, low volatility
            vol = curr_p * 0.0006
            delta = np.random.randn() * vol
            base_vol = 50.0
        elif pos_in_cycle < 95:
            # Manipulation / Judas Swing: sharp spike in opposite direction to grab liquidity
            vol = curr_p * 0.0022
            delta = -trend_dir * (abs(np.random.randn()) + 0.8) * vol
            base_vol = 250.0
        elif pos_in_cycle < 180:
            # Distribution: Strong impulsive displacement in true trend direction
            vol = curr_p * 0.0030
            delta = trend_dir * (abs(np.random.randn()) + 1.2) * vol
            base_vol = 600.0
        else:
            # Retracement / Pullback towards 50% equilibrium / FVG mitigation
            vol = curr_p * 0.0010
            delta = -trend_dir * 0.4 * abs(np.random.randn()) * vol + (np.random.randn() * vol * 0.5)
            base_vol = 120.0

        bar_open = curr_p
        curr_p += delta
        bar_close = curr_p

        # Candle wicks
        wick_up = abs(np.random.randn()) * (vol * 0.3)
        wick_down = abs(np.random.randn()) * (vol * 0.3)

        bar_high = max(bar_open, bar_close) + wick_up
        bar_low = min(bar_open, bar_close) - wick_down
        bar_volume = base_vol + abs(np.random.randn()) * (base_vol * 0.4)

        opens[i] = bar_open
        highs[i] = bar_high
        lows[i] = bar_low
        closes[i] = bar_close
        volumes[i] = bar_volume

    df = pd.DataFrame({
        'open': opens,
        'high': highs,
        'low': lows,
        'close': closes,
        'volume': volumes
    }, index=timestamps)

    df.index.name = 'datetime'
    return df
