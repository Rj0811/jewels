import unittest
import tempfile
from pathlib import Path
from journal import Journal

class JournalTests(unittest.TestCase):
    def test_receipt_order(self):
        with Journal(":memory:") as j:
            j.append("X","trade",102,{"price":2},observed_ts=103)
            j.append("X","trade",101,{"price":1},observed_ts=104)
            self.assertEqual([r["exchange_ts"] for r in j.replay("X")],[102,101])
    def test_duplicate(self):
        with Journal(":memory:") as j:
            j.append("X","trade",100,{"price":1},source_id="a")
            self.assertIsNone(j.append("X","trade",100,{"price":1},source_id="a"))
            with self.assertRaises(ValueError):
                j.append("X","trade",100,{"price":2},source_id="a")
    def test_persistence(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"events.db"
            with Journal(p) as j:
                j.append("X","quote",100,{"bid":1,"ask":2})
            with Journal(p) as j:
                self.assertEqual(len(list(j.replay("X"))),1)
    def test_bounds_and_symbol(self):
        with Journal(":memory:") as j:
            a=j.append("X","trade",100,{})
            b=j.append("X","trade",101,{})
            j.append("Y","trade",102,{})
            j.append("X","trade",103,{})
            self.assertEqual([r["seq"] for r in j.replay("X",a,b)],[b])
    def test_nonfinite(self):
        with Journal(":memory:") as j:
            with self.assertRaises(ValueError):
                j.append("X","trade",100,{"price":float("nan")})
