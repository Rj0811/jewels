import unittest

import pandas as pd

from ict_smc_system.backtester import SMCBacktester


class TestBacktesterStrategyBreakdown(unittest.TestCase):
    def _signals(self, include_strategy=True):
        data = {
            "open": [100.0, 101.0, 100.0, 99.0],
            "high": [100.5, 103.0, 100.5, 99.5],
            "low": [99.5, 100.5, 99.5, 97.0],
            "close": [100.0, 102.5, 100.0, 97.5],
            "signal": ["BUY", "", "SELL", ""],
            "entry_price": [100.0, 0.0, 100.0, 0.0],
            "stop_loss": [99.0, 0.0, 101.0, 0.0],
            "take_profit": [102.0, 0.0, 98.0, 0.0],
            "risk_reward": [2.0, 0.0, 2.0, 0.0],
        }
        if include_strategy:
            data["strategy"] = ["reversal", "", "scalping", ""]
        return pd.DataFrame(data, index=pd.date_range("2026-01-01", periods=4, freq="5min"))

    def test_metrics_are_grouped_by_strategy(self):
        result = SMCBacktester(slippage_pct=0.0, enable_partial_tp=False).run_backtest(self._signals())
        summary = result["summary"]
        self.assertEqual(summary["total_trades"], 2)
        self.assertEqual(set(summary["by_strategy"]), {"reversal", "scalping"})
        self.assertEqual(summary["by_strategy"]["reversal"]["total_trades"], 1)
        self.assertEqual(summary["by_strategy"]["scalping"]["total_trades"], 1)
        self.assertEqual(summary["by_strategy"]["reversal"]["total_r_return"], 2.0)
        self.assertEqual(summary["by_strategy"]["scalping"]["total_r_return"], 2.0)
        self.assertEqual(set(result["trades_df"]["strategy"]), {"reversal", "scalping"})

    def test_missing_strategy_column_defaults_to_reversal(self):
        result = SMCBacktester(slippage_pct=0.0, enable_partial_tp=False).run_backtest(
            self._signals(include_strategy=False)
        )
        self.assertEqual(set(result["trades_df"]["strategy"]), {"reversal"})
        self.assertEqual(result["summary"]["by_strategy"]["reversal"]["total_trades"], 2)

    def test_empty_input_has_empty_strategy_breakdown(self):
        frame = self._signals().iloc[0:0]
        result = SMCBacktester().run_backtest(frame)
        self.assertEqual(result["summary"]["by_strategy"], {})


if __name__ == "__main__":
    unittest.main()
