import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from journal import Journal
from research_replay import replay
from audit import audit


class SegmentReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"feed.sqlite"

    def write(self, invalid=False, trailing=False):
        with Journal(self.path) as j:
            for t,reason in [(100,"session_start"),(103,"feed_interrupted")]:
                j.append("X","feed_reset",t,{"reason":reason},observed_ts=t)
                bid=110 if t==103 else 99
                ask=bid if invalid and t==103 else bid+1
                j.append("X","book",t+1,{"buy":[{"price":bid,"size":2}],
                         "sell":[{"price":ask,"size":2}]},observed_ts=t+1)
                j.append("X","trade",t+2,{"price":ask,"size":1,"side":"buy"},observed_ts=t+2)
            if trailing:
                j.append("X","feed_reset",107,{"reason":"feed_interrupted"},observed_ts=107)

    def test_strict_gate_and_independent_segments(self):
        self.write()
        self.assertFalse(audit(self.path,"X")["basic_quality_check"])
        self.assertFalse(replay(self.path,"X",1)["eligible"])
        before=self.path.read_bytes()
        r=replay(self.path,"X",1,segments=True,cadence=1)
        self.assertTrue(r["eligible"])
        self.assertFalse(r["audit"]["basic_quality_check"])
        self.assertEqual(r["eligible_segments"],2)
        self.assertEqual([(s["start_seq"],s["end_seq"]) for s in r["segments"]],[(1,3),(4,6)])
        self.assertTrue(all(s["snapshots"]==2 and not s["candidates"] for s in r["segments"]))
        self.assertFalse(r["execution_enabled"])
        self.assertFalse(r["completeness_verified"])
        self.assertEqual(before,self.path.read_bytes())

    def test_invalid_book_not_waived(self):
        self.write(invalid=True)
        r=replay(self.path,"X",1,segments=True)
        self.assertFalse(r["eligible"])
        self.assertIn("invalid_book_payload",r["audit"]["issues"])

    def test_empty_trailing_segment_not_eligible(self):
        self.write(trailing=True)
        r=replay(self.path,"X",1,segments=True)
        self.assertEqual(r["eligible_segments"],2)
        self.assertEqual(len(r["segments"]),3)
        self.assertFalse(r["segments"][-1]["eligible"])

    def test_outcomes_and_dedup_do_not_cross_reset(self):
        with Journal(self.path) as j:
            for t,bid in ((100,99),(103,110)):
                j.append("X","feed_reset",t,{"reason":"feed_interrupted" if t==103 else "session_start"},observed_ts=t)
                for at in (t+.1,t+1):
                    j.append("X","book",at,{"buy":[{"price":bid,"size":2}],
                             "sell":[{"price":bid+1,"size":2}]},observed_ts=at)
                j.append("X","trade",t+2,{"price":bid+1,"size":1,"side":"buy"},observed_ts=t+2)
        class FakePipeline:
            def __init__(self,*args):
                self.now=None
            def ingest(self,event):
                self.now=event["observed_ts"]
            def snapshot(self):
                return {"candidate":{"model":"test","side":"BUY","trigger_ts":100,
                    "observed_ts":self.now,"entry_reference":100,
                    "target_reference":110,"stop_reference":95}}
        with patch("research_replay.Pipeline",FakePipeline):
            r=replay(self.path,"X",1,segments=True,cadence=1,cutoff=10000,cost_points=0)
        for s in r["segments"]:
            self.assertEqual(len(s["candidates"]),1)
            outcome=s["evaluation"]["partitions"]["development"]["overall"]
            self.assertEqual(outcome["censored"],1)
            self.assertEqual(outcome["targets"],0)

    def test_missing_file_not_created(self):
        import sqlite3
        with self.assertRaises(sqlite3.OperationalError):
            replay(self.path,"X",1,segments=True)
        self.assertFalse(self.path.exists())
