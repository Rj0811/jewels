import unittest
import pandas as pd
from ict_smc_system.patterns import SMCPatternEngine, FVG, Direction, SwingPoint, SwingType
from ict_smc_system.pro_trader_brain import ProTraderBrain


class Phase2Regression(unittest.TestCase):
    def test_fvg_lifecycle(self):
        t = pd.Timestamp("2026-01-01", tz="UTC")
        f = FVG("test", Direction.BULLISH, 102, 100, 101, t, 0)
        self.assertEqual(f.lifecycle, "FRESH")
        f.update_lifecycle(103, 101.5, 102, t + pd.Timedelta(minutes=1))
        self.assertEqual(f.lifecycle, "TOUCHED")
        f.update_lifecycle(103, 100.5, 102, t + pd.Timedelta(minutes=2))
        self.assertEqual(f.lifecycle, "MITIGATED")
        f.update_lifecycle(102, 99, 99.5, t + pd.Timedelta(minutes=3))
        self.assertEqual(f.lifecycle, "INVALIDATED")
        self.assertIsNotNone(f.filled_time)

    def test_structure_prefix_invariance(self):
        engine = SMCPatternEngine(swing_left_bars=2, swing_right_bars=2)
        values = [100,101,103,101,100,99,101,104,102,100,98,101,105,103,100,97,101,106,102,98] * 3
        idx = pd.date_range("2026-01-01", periods=len(values), freq="5min", tz="UTC")
        df = pd.DataFrame({"open":values,"high":[x+1 for x in values],
                           "low":[x-1 for x in values],"close":values}, index=idx)
        def events(frame):
            return [(e.timestamp,e.direction,e.event_type,e.displaced)
                    for e in engine.detect_mss(frame,engine.detect_swings(frame))]
        full = events(df)
        for end in range(15,len(df)):
            self.assertEqual(events(df.iloc[:end]), [e for e in full if e[0] <= idx[end-1]])

    def test_nearer_target_blocks_trade(self):
        pools = [{"type":"buy_side","price":101,"swept":False},
                 {"type":"buy_side","price":104,"swept":False}]
        self.assertIsNone(ProTraderBrain._nearest_target(True,100,1,2,5,pools,[],[],None))

    def test_po3_requires_timezone(self):
        idx = pd.date_range("2026-01-01",periods=10,freq="5min")
        df = pd.DataFrame({"open":100,"high":101,"low":99,"close":100},index=idx)
        self.assertIsNone(ProTraderBrain.compute_midnight_fibs(df,{},100))


if __name__ == "__main__":
    unittest.main()
