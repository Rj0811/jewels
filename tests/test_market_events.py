import unittest
from ict_smc_system.market_events import analyze_market_events, format_telegram_alert

class MarketEventTests(unittest.TestCase):
    def test_sell_side_sweep_emits_bullish_event(self):
        bars = []
        for i in range(25):
            bars.append({"time": i * 60, "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1})
        bars[-1] = {"time": 24*60, "open": 99.5, "high": 100, "low": 97, "close": 100.2, "volume": 1}
        result = analyze_market_events({"1m": bars}, "XAUTUSD")
        self.assertEqual(result["events"][0]["kind"], "SELL_SIDE_LIQUIDITY_SWEEP")
        self.assertEqual(result["verification"]["direction"], "bullish")
        self.assertFalse(result["verification"]["entry_confirmed"])\n        self.assertIn("WAIT", format_telegram_alert(result)[-1]["text"])

    def test_trade_is_never_marked_entry_confirmed(self):
        bars = []
        for i in range(25):
            bars.append({"time": i * 60, "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1})
        bars[-1] = {"time": 24*60, "open": 99.5, "high": 100, "low": 97, "close": 100.2, "volume": 1}
        result = analyze_market_events({"1m": bars}, "XAUTUSD")
        self.assertFalse(result["verification"]["entry_confirmed"])

    def test_insufficient_data_is_silent(self):
        result = analyze_market_events({"1m": []})
        self.assertEqual(result["status"], "insufficient_data")
        self.assertEqual(result["events"], [])

if __name__ == "__main__":
    unittest.main()
