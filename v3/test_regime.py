import unittest
from regime import Bar, classify

def bars(direction=1):
    return [Bar(i*60,1000+direction*i,1001+direction*i,999+direction*i,1000+direction*i) for i in range(61)]

class RegimeTests(unittest.TestCase):
    def test_bull(self):
        self.assertEqual(classify(bars(),3660)["regime"],"bullish_trend")
    def test_bear(self):
        self.assertEqual(classify(bars(-1),3660)["regime"],"bearish_trend")
    def test_balance(self):
        b=[Bar(i*60,100+i%2,102,99,100+i%2) for i in range(61)]
        self.assertEqual(classify(b,3660)["regime"],"balanced")
    def test_missing(self):
        b=bars()
        b[30]=Bar(1801,1030,1031,1029,1030)
        self.assertEqual(classify(b,3660)["regime"],"unknown")
    def test_open_bar(self):
        self.assertEqual(classify(bars(),3659)["regime"],"unknown")
    def test_stale(self):
        self.assertEqual(classify(bars(),3720)["regime"],"unknown")
