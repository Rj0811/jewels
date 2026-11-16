import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ict_smc_system.paper_trading import PaperTradingLedger, find_paper_setups


class PaperTradingLedgerTests(unittest.TestCase):
    def test_missing_timeframes_produce_no_trade(self):
        bars = {"1m": [], "5m": [], "15m": [], "1h": []}
        self.assertEqual(find_paper_setups(bars), [])

    def test_paper_trade_is_idempotent_and_closes_at_target(self):
        setup = {
            "direction": "bullish", "sweep_time": 0, "sweep_level": 99.0,
            "sweep_extreme": 98.0, "trigger_time": 30, "fvg_low": 100.0,
            "fvg_high": 101.0, "retest_time": 45, "entry_time": 60,
            "entry": 100.0, "stop": 98.0, "stop_distance": 2.0,
            "bias_15m": "bullish", "counter_15m": False
        }
        base_bars = {
            "1m": [
                {"time": 0, "open": 100, "high": 101, "low": 99, "close": 100},
                {"time": 60, "open": 100, "high": 101, "low": 99, "close": 100}
            ],
            "5m": [{"time": 0, "open": 100, "high": 101, "low": 99, "close": 100}],
            "15m": [{"time": 0, "open": 100, "high": 101, "low": 99, "close": 100}],
            "1h": [{"time": 0, "open": 100, "high": 101, "low": 99, "close": 100}]
        }
        with tempfile.TemporaryDirectory() as directory:
            ledger = PaperTradingLedger(Path(directory) / "trades.json", spread_points=0.5)
            ledger._write({"schema_version": 1, "mode": "paper_only", "started_at": -1, "trades": []})
            with patch("ict_smc_system.paper_trading.find_paper_setups", return_value=[setup]):
                first = ledger.update("XAUUSD", base_bars)
                second = ledger.update("XAUUSD", base_bars)
                self.assertEqual(first["total_trades"], 1)
                self.assertEqual(second["total_trades"], 1)
                self.assertEqual(second["open_trades"], 1)

                closed_bars = {**base_bars, "1m": base_bars["1m"] + [
                    {"time": 120, "open": 100, "high": 106, "low": 99.5, "close": 105}
                ]}
                final = ledger.update("XAUUSD", closed_bars)
                self.assertEqual(final["closed_trades"], 1)
                self.assertEqual(final["wins"], 1)
                self.assertEqual(final["trades"][0]["exit_reason"], "TARGET")
                self.assertAlmostEqual(final["trades"][0]["net_points"], 4.5)


if __name__ == "__main__":
    unittest.main()
