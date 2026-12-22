import tempfile
import unittest
from pathlib import Path
from journal import Journal
from audit import audit

class AuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=str(Path(self.tmp.name)/"audit.sqlite")
        self.j=Journal(self.path)
        self.addCleanup(self.j.close)

    def book(self,ts,obs=None,crossed=False):
        self.j.append("X","book",ts,{"buy":[{"price":100 if crossed else 99,"size":2}],"sell":[{"price":100,"size":2}]},observed_ts=ts if obs is None else obs)

    def trade(self,ts,obs=None,size=2):
        self.j.append("X","trade",ts,{"price":100,"size":size,"side":"buy"},observed_ts=ts if obs is None else obs)

    def test_healthy(self):
        self.book(100)
        self.trade(100,101)
        self.book(102)
        result=audit(self.path,"X")
        self.assertTrue(result["basic_quality_check"])
        self.assertEqual(result["counts"]["book"],2)
        self.assertEqual(result["max_trade_age_seconds"],1)
        self.assertFalse(result["completeness_verified"])

    def test_invalid_payload(self):
        self.book(100,crossed=True)
        self.trade(101,size=-1)
        result=audit(self.path,"X")
        self.assertFalse(result["basic_quality_check"])
        self.assertEqual(result["issues"]["invalid_book_payload"],1)
        self.assertEqual(result["issues"]["invalid_trade_payload"],1)

    def test_regression(self):
        self.book(100)
        self.trade(102,103)
        self.trade(101,104)
        result=audit(self.path,"X")
        self.assertEqual(result["issues"]["market_timestamp_regression"],1)

    def test_gap(self):
        self.book(100)
        self.trade(101)
        self.book(111)
        result=audit(self.path,"X")
        self.assertEqual(result["issues"]["book_gap"],1)
        self.assertEqual(result["max_book_gap_seconds"],11)

    def test_reset_boundary(self):
        self.book(100)
        self.trade(101)
        self.j.append("X","feed_reset",110,{},observed_ts=110)
        self.book(150)
        self.trade(151)
        result=audit(self.path,"X")
        self.assertTrue(result["basic_quality_check"])
        self.assertEqual(result["reset_markers"],1)

    def test_empty_symbol(self):
        self.book(100)
        self.trade(101)
        self.assertFalse(audit(self.path,"Y")["basic_quality_check"])

    def test_missing_database(self):
        missing=Path(self.tmp.name)/"missing.sqlite"
        import sqlite3
        with self.assertRaises(sqlite3.OperationalError):
            audit(missing,"X")
        self.assertFalse(missing.exists())
