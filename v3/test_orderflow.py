import unittest
from engine import Trade
from orderflow import features

class OrderFlowTests(unittest.TestCase):
    def test_empty(self):
        f=features([],100,0.1)
        self.assertIsNone(f["vwap"])
        self.assertIsNone(f["delta_fraction"])
        self.assertEqual(f["buy_stacks"],[])
    def test_window_and_delta(self):
        f=features([Trade(1,100,100,"buy"),Trade(90,100,3,"buy"),
                    Trade(95,101,1,"sell"),Trade(101,102,50,"buy")],100,1)
        self.assertEqual(f["delta"],2)
        self.assertEqual(f["vwap"],100.25)
        self.assertEqual(f["poc"],100)
    def test_diagonal_stack(self):
        trades=[Trade(90,100,1,"sell"),Trade(91,101,6,"buy"),
                Trade(92,101,1,"sell"),Trade(93,102,6,"buy"),
                Trade(94,102,1,"sell"),Trade(95,103,6,"buy")]
        self.assertEqual(features(trades,100,1)["buy_stacks"],[[101,102,103]])
    def test_no_zero_denominator_signal(self):
        f=features([Trade(90,101,100,"buy")],100,1)
        self.assertEqual(f["buy_stacks"],[])
        self.assertIsNone(f["absorption"])
    def test_invalid_tick(self):
        with self.assertRaises(ValueError):
            features([],100,0)
