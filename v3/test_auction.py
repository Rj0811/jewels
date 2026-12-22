import unittest
from engine import Trade
from auction import profile, location

class AuctionTests(unittest.TestCase):
    def test_profile(self):
        t=[Trade(10,99,2,"buy"),Trade(11,100,6,"sell"),Trade(12,101,2,"buy")]
        p=profile(t,0,20,1)
        self.assertEqual(p["poc"],100)
        self.assertEqual(p["vwap"],100)
        self.assertEqual(p["val"],99)
        self.assertEqual(p["vah"],100)
        self.assertAlmostEqual(p["value_fraction_actual"],.8)
        self.assertEqual(p["hvn"],[100])
    def test_window(self):
        p=profile([Trade(0,100,1,"buy"),Trade(20,200,1,"sell")],0,20,1)
        self.assertEqual(p["volume"],1)
    def test_empty(self):
        p=profile([],0,20,1)
        self.assertIsNone(p["poc"])
        self.assertEqual(location(100,p),"unknown")
    def test_location(self):
        p=profile([Trade(10,100,1,"buy")],0,20,1)
        self.assertEqual(location(101,p),"above_value")
        self.assertEqual(location(99,p),"below_value")
        self.assertEqual(location(100,p),"inside_value")
    def test_invalid(self):
        with self.assertRaises(ValueError):
            profile([],0,20,0)
