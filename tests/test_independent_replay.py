import unittest
import pandas as pd
from run_independent_replay import choose, completed_frames

class ReplayTests(unittest.TestCase):
    def test_positive_signal(self):
        s = dict(strategy="reversal", status="TRIGGERED", direction="LONG",
                 triggerTime=100, entryPrice=100., stopLoss=99., takeProfit=103.)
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
