import unittest
from decimal import Decimal
from fills import simulate_fill
B=[dict(price=99,size=2),dict(price=98,size=3)]
A=[dict(price=100,size=2),dict(price=101,size=3)]
class FillTests(unittest.TestCase):
    def test_buy(self):
        r=simulate_fill("BUY",4,B,A)
        self.assertTrue(r["complete"])
        self.assertEqual(Decimal(r["average_price"]),Decimal("100.5"))
    def test_sell(self):
        r=simulate_fill("SELL",4,B,A)
        self.assertEqual(Decimal(r["average_price"]),Decimal("98.5"))
    def test_partial(self):
        r=simulate_fill("BUY",6,B,A)
        self.assertFalse(r["complete"])
        self.assertEqual(r["unfilled"],"1")
    def test_crossed(self):
        with self.assertRaises(ValueError):
            simulate_fill("BUY",1,B,[dict(price=98,size=1)])
