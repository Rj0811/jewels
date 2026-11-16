"""Tests for XAUUSD v3 hybrid analysis and candle-close sequencing."""
import unittest

from ict_smc_system.scalp import (
    analyze_xauusd_hybrid, _latest_confirmed_sweep, _closed_candles,
)


class TestXauusdHybrid(unittest.TestCase):
    def bars(self, count, step, start, base=100.0):
        return [{"time": start + i * step, "open": base, "high": base + 0.2,
                 "low": base - 0.2, "close": base + 0.1} for i in range(count)]

    def test_rejects_non_xau_symbol(self):
        with self.assertRaises(ValueError):
            analyze_xauusd_hybrid({}, symbol="PAXGUSD", now=9_999_999)

    def test_forming_5m_sweep_is_not_confirmed_before_close(self):
        rows = self.bars(11, 300, 1_000_000)
        rows[-1].update(low=98.0, close=100.5)
        self.assertIsNone(_latest_confirmed_sweep(rows, "bullish", 1_003_100))
        self.assertIsNotNone(_latest_confirmed_sweep(rows, "bullish", 1_003_300))

    def test_sweep_expires_after_eight_closed_bars(self):
        rows = self.bars(19, 300, 1_000_000)
        rows[10].update(low=98.0, close=100.5)
        self.assertIsNone(_latest_confirmed_sweep(rows, "bullish", 1_005_700))

    def test_forming_candles_are_excluded(self):
        now = 2_000_100
        rows = self.bars(3, 60, 2_000_000)
        self.assertEqual(len(_closed_candles(rows, "1m", now)), 1)

    def test_insufficient_data_is_safe(self):
        result = analyze_xauusd_hybrid({}, symbol="XAUUSD", now=9_999_999)
        self.assertEqual(result["status"], "DATA_INSUFFICIENT")
        self.assertEqual(result["symbol"], "XAUUSD")


if __name__ == "__main__":
    unittest.main()
