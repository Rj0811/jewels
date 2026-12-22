import unittest
from pipeline import Pipeline

def event(seq,kind,payload,ts=100,observed=100):
    return {"symbol":"X","seq":seq,"kind":kind,"exchange_ts":ts,
            "observed_ts":observed,"payload":payload}

class PipelineTests(unittest.TestCase):
    def test_warmup(self):
        p=Pipeline("X",1)
        p.ingest(event(1,"trade",{"price":100,"size":2,"side":"buy"}))
        self.assertEqual(p.snapshot()["decision"],"WAIT")
        self.assertIsNone(p.snapshot()["candidate"])
    def test_book(self):
        p=Pipeline("X",1)
        p.ingest(event(1,"book",{"buy":[{"price":99,"size":2}],"sell":[{"price":101,"size":3}]}))
        self.assertEqual(p.engine.bid,99)
        self.assertTrue(p.depth.snapshot(100)["fresh"])
    def test_reset(self):
        p=Pipeline("X",1)
        p.ingest(event(1,"trade",{"price":100,"size":2,"side":"buy"}))
        p.ingest(event(2,"feed_reset",{}))
        self.assertIsNone(p.started)
        self.assertEqual(len(p.engine.trades),0)
    def test_sequence(self):
        p=Pipeline("X",1)
        p.ingest(event(1,"feed_reset",{}))
        with self.assertRaises(ValueError):
            p.ingest(event(1,"feed_reset",{}))
    def test_open_bar(self):
        p=Pipeline("X",1)
        with self.assertRaises(ValueError):
            p.ingest(event(1,"bar",{"interval":60,"open":100,"high":101,"low":99,"close":100}))
