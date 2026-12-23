import unittest
from history import validate_candles

def row(t, **kw):
    return dict(time=t,open=100,high=102,low=99,close=101)|kw

class HistoryTests(unittest.TestCase):
    def check(self, rows):
        return validate_candles(rows,interval=60,start=60,end=180)

    def test_sorted_closed_only(self):
        self.assertEqual([b["ts"] for b in self.check([row(180),row(120),row(60)])],[60,120])

    def test_missing(self):
        with self.assertRaises(ValueError):
            self.check([row(60)])

    def test_conflicting_duplicate(self):
        with self.assertRaises(ValueError):
            self.check([row(60),row(60,close=102),row(120)])

    def test_identical_duplicate(self):
        self.assertEqual(len(self.check([row(60),row(60),row(120)])),2)

    def test_invalid_ohlc(self):
        with self.assertRaises(ValueError):
            self.check([row(60,high=98),row(120)])

    def test_unaligned(self):
        with self.assertRaises(ValueError):
            self.check([row(61),row(120)])
