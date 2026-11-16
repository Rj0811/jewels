"""Tests for the PAXGUSD-only close-confirmed scalp analysis."""
import unittest

from ict_smc_system.scalp import analyze_paxg_scalp, _find_liquidity_sweep, _market_bias


class TestPaxgScalpAnalysis(unittest.TestCase):
    def _bars(self, count, step=60, start=1_000_000, base=100.0, trend=0.0):
        rows = []
        for i in range(count):
            price = base + i * trend
            rows.append({
                "time": start + i * step,
                "open": price,
                "high": price + 0.2,
                "low": price - 0.2,
                "close": price + 0.1,
                "volume": 1,
            })
        return rows

    def test_rejects_non_paxg_symbol(self):
        with self.assertRaises(ValueError):
            analyze_paxg_scalp({}, symbol="XAUUSD", now=9_999_999)

    def test_bullish_bias_requires_directional_breakout(self):
        bars = self._bars(24, step=900, trend=0.5)
        bars[-1]["high"] = bars[-1]["close"] + 0.2
        self.assertEqual(_market_bias(bars), "bullish")

    def test_bullish_sweep_must_wick_below_and_close_back_above(self):
        bars = self._bars(21, step=300)
        bars[-1].update(low=98.0, close=100.5)
        sweep = _find_liquidity_sweep(bars, "bullish")
        self.assertIsNotNone(sweep)
        self.assertEqual(sweep["extreme"], 98.0)
        bars[-1]["close"] = 97.5
        self.assertIsNone(_find_liquidity_sweep(bars, "bullish"))

    def test_pipeline_waits_for_sweep_when_bias_is_bullish(self):
        now = 9_999_999
        m15 = self._bars(25, step=900, start=1_000_000, trend=0.5)
        m5 = self._bars(25, step=300, start=2_000_000, base=100.0)
        m1 = self._bars(40, step=60, start=3_000_000, base=100.0)
        result = analyze_paxg_scalp(
            {"15m": m15, "5m": m5, "1m": m1},
            symbol="PAXGUSD",
            now=now,
        )
        self.assertEqual(result["bias"], "bullish")
        self.assertEqual(result["status"], "WAITING_FOR_SWEEP")
        self.assertTrue(result["closedCandleOnly"])

    def test_forming_candles_are_excluded(self):
        now = 9_999_999
        m15 = self._bars(25, step=900, start=1_000_000, trend=0.5)
        m5 = self._bars(25, step=300, start=2_000_000)
        m1 = self._bars(40, step=60, start=3_000_000)
        m1.append({"time": now - 30, "open": 100, "high": 101, "low": 99, "close": 100.5})
        result = analyze_paxg_scalp({"15m": m15, "5m": m5, "1m": m1}, now=now)
        self.assertEqual(result["timeframes"]["1m"], 40)


if __name__ == "__main__":
    unittest.main()
