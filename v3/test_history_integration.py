import unittest
from journal import Journal
from runtime import Runtime
from pipeline import Pipeline

def history(now):
    return {i:[dict(ts=t,open=100,high=101,low=99,close=100) for t in range(now//i*i-100*i,now//i*i,i)] for i in (60,300)}

class HistoryIntegrationTests(unittest.TestCase):
    def test_seed_replay(self):
        now=1800000000
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.seed_history(history(now),now)
            p=Pipeline("X",1)
            for event in j.replay("X"):
                p.ingest(event)
            self.assertEqual(len(p.bars[60]),100)
            self.assertEqual(len(p.bars[300]),100)
            self.assertIsNone(p.started)
            self.assertIsNone(p.snapshot()["candidate"])
            self.assertEqual(len(p.engine.trades),0)
            with self.assertRaises(ValueError):
                r.seed_history(history(now),now)

    def test_invalid_second_timeframe_is_atomic(self):
        now=1800000000
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            h=history(now)
            h[300].pop(50)
            with self.assertRaises(ValueError):
                r.seed_history(h,now)
            self.assertEqual(list(j.replay("X")),[])
