import unittest
import pandas as pd
from run_independent_replay import choose, completed_frames

class ReplayTests(unittest.TestCase):
    def test_positive_signal(self):
        s = dict(strategy="reversal", status="TRIGGERED", direction="LONG",
                 triggerTime=90, timestamp=100, entryPrice=100., stopLoss=99., takeProfit=103.)
        seen = set()
        self.assertEqual(choose([s], "reversal", 100, seen), s)
        self.assertIsNone(choose([s], "reversal", 100, seen))
        self.assertIsNone(choose([s], "reversal", 99, set()))

    def test_completed_hour(self):
        idx = pd.date_range("2026-05-18", periods=120, freq="min", tz="UTC")
        raw = pd.DataFrame(dict(open=1., high=2., low=1., close=2., volume=1.), index=idx)
        h = completed_frames(raw)["1h"]
        self.assertEqual(h.index[0], idx[0]+pd.Timedelta(hours=1))
        self.assertEqual(h.index.searchsorted(idx[59], side="right"), 0)
        self.assertEqual(h.index.searchsorted(idx[60], side="right"), 1)

    def test_lifecycle_rejects_future_and_stale(self):
        s = dict(strategy="continuation", status="TRIGGERED_CONTINUATION",
                 direction="LONG", triggerTime=90, timestamp=100,
                 executionTimeframe="5m", entryPrice=100., stopLoss=99.,
                 takeProfit=103., riskReward=3.)
        seen = set()
        self.assertIsNone(choose([s], "continuation", 99, seen))
        self.assertIsNone(choose([s], "continuation", 101, seen))
        self.assertIsNone(choose([dict(s, triggerTime=101)], "continuation", 100, seen))
        self.assertEqual(choose([s], "continuation", 100, seen), s)
        self.assertIsNone(choose([dict(s, timestamp=105, stopLoss=98.)], "continuation", 105, seen))

    def test_lifecycle_to_backtester(self):
        from ict_smc_system.backtester import SMCBacktester
        s = dict(strategy="continuation", status="TRIGGERED_CONTINUATION",
                 direction="LONG", triggerTime=90, timestamp=100,
                 entryPrice=100., stopLoss=99., takeProfit=103., riskReward=3.)
        accepted = choose([s], "continuation", 100, set())
        idx = pd.to_datetime([100, 400, 700], unit="s", utc=True)
        df = pd.DataFrame(dict(open=[100.,100.,100.], high=[100.5,104.,101.],
            low=[99.5,100.5,99.5], close=[100.,103.,100.],
            signal=["BUY","HOLD","HOLD"], strategy=["continuation"]*3,
            entry_price=[accepted["entryPrice"],float("nan"),float("nan")],
            stop_loss=[accepted["stopLoss"],float("nan"),float("nan")],
            take_profit=[accepted["takeProfit"],float("nan"),float("nan")],
            risk_reward=[accepted["riskReward"],float("nan"),float("nan")]), index=idx)
        result = SMCBacktester().run_backtest(df)
        self.assertEqual(result["summary"]["total_trades"], 1)
