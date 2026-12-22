import unittest
from decimal import Decimal
from costs import estimate_linear_cost, maximum_stop

class CostTests(unittest.TestCase):
    def test_round_trip(self):
        r=estimate_linear_cost(entry=2000,exit=2010,point_value=.1,taker_rate=.0005,slippage_points=.2)
        self.assertEqual(Decimal(r["cost_points"]),Decimal("2.205"))
        self.assertFalse(r["taxes_included"])
    def test_stop(self):
        self.assertEqual(maximum_stop(10,.2),Decimal("4.7"))
    def test_impossible(self):
        with self.assertRaises(ValueError):
            maximum_stop(10,4)
    def test_invalid_rate(self):
        with self.assertRaises(ValueError):
            estimate_linear_cost(entry=2000,exit=2010,point_value=1,taker_rate=-.1)
