"""
Unit Tests for ICT / SMC Quantitative Trading System.
"""

import unittest
import pandas as pd
import numpy as np

from ict_smc_system import (
    DataEngine,
    SMCPatternEngine,
    Direction,
    SwingType,
    MTFICTStrategy,
    SMCBacktester,
    generate_synthetic_ict_data
)


class TestICTSMCSystem(unittest.TestCase):

    def setUp(self):
        self.df_5m = generate_synthetic_ict_data(n_bars=600, start_price=2000.0, timeframe_minutes=5, seed=42)
        self.pattern_engine = SMCPatternEngine(swing_left_bars=2, swing_right_bars=2)

    def test_resampling_integrity(self):
        df_1h = DataEngine.resample_candles(self.df_5m, "1h")
        self.assertGreater(len(df_1h), 0)
        self.assertIn('bar_close_time', df_1h.columns)
        self.assertTrue((df_1h['bar_close_time'] > df_1h['bar_open_time']).all())

    def test_fvg_detection_and_mitigation(self):
        # Create explicit 3-candle bullish FVG: low[2] > high[0]
        dates = pd.date_range("2026-01-01", periods=4, freq="1h", tz="UTC")
        df_fvg = pd.DataFrame({
            'open':  [100.0, 102.0, 108.0, 105.0],
            'high':  [101.0, 107.0, 110.0, 106.0],
            'low':   [99.0,  102.0, 104.0, 100.5],
            'close': [100.5, 106.5, 109.0, 101.0],
            'volume': [100, 500, 300, 400]
        }, index=dates)

        fvgs = self.pattern_engine.detect_fvgs(df_fvg)
        self.assertEqual(len(fvgs), 1)
        self.assertEqual(fvgs[0].direction, Direction.BULLISH)
        self.assertEqual(fvgs[0].top, 104.0)
        self.assertEqual(fvgs[0].bottom, 101.0)
        # Bar 3 low is 100.5, which mitigates the gap (100.5 <= 104.0)
        self.assertTrue(fvgs[0].mitigated)

    def test_dealing_range_equilibrium(self):
        swings = self.pattern_engine.detect_swings(self.df_5m)
        dr = self.pattern_engine.calculate_dealing_range(swings)
        self.assertIsNotNone(dr)
        self.assertGreater(dr.swing_high, dr.swing_low)
        self.assertAlmostEqual(dr.equilibrium, (dr.swing_high + dr.swing_low) / 2.0)
        self.assertEqual(dr.classify_zone(dr.swing_high), "PREMIUM")
        self.assertEqual(dr.classify_zone(dr.swing_low), "DISCOUNT")

    def test_strategy_and_backtester_pipeline(self):
        df_1h = DataEngine.resample_candles(self.df_5m, "1h")
        strategy = MTFICTStrategy(htf_timeframe="1h", ltf_timeframe="5m", pattern_engine=self.pattern_engine)
        signals = strategy.generate_signals(self.df_5m, df_1h)

        self.assertEqual(len(signals), len(self.df_5m))
        self.assertIn('signal', signals.columns)
        self.assertIn('htf_bias', signals.columns)

        backtester = SMCBacktester()
        results = backtester.run_backtest(signals)
        self.assertIn('summary', results)
        self.assertIn('trades_df', results)


if __name__ == '__main__':
    unittest.main()
