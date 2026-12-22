"""Unit tests for the independent paper engine. Run from repo root:
python -m unittest discover -s v3 -p 'test_*.py'
"""
import unittest
from engine import Engine, Trade

class EngineTests(unittest.TestCase):
    def test_footprint(self):
        e=Engine()
        e.trade(Trade(100,4500,3,"buy"))
        e.trade(Trade(101,4500,1,"sell"))
        s=e.snapshot(102)
        self.assertEqual(s["delta_60s"],2)
        self.assertEqual(s["footprint_60s"]["4500"],{"buy":3,"sell":1})
        self.assertIsNone(s["probability"])

    def test_long_executable_prices(self):
        e=Engine()
        e.quote(100,4500,4500.5)
        self.assertEqual(e.paper_entry("BUY",100)["entry"],4500.5)
        e.quote(101,4510.5,4511)
        self.assertEqual(e.closed[-1]["gross_points"],10)
        self.assertIsNone(e.position)

    def test_short_stop(self):
        e=Engine()
        e.quote(100,4500,4500.5)
        e.paper_entry("SELL",100)
        e.quote(101,4504.5,4505)
        self.assertEqual(e.closed[-1]["gross_points"],-5)

    def test_stale_quote(self):
        e=Engine()
        e.quote(100,4500,4500.5)
        with self.assertRaises(ValueError):
            e.paper_entry("BUY",106)

    def test_disconnect(self):
        e=Engine()
        e.quote(100,4500,4500.5)
        e.reset_feed()
        self.assertFalse(e.snapshot(101)["quote_fresh"])
        with self.assertRaises(ValueError):
            e.paper_entry("BUY",101)

    def test_invalid_trade(self):
        e=Engine()
        with self.assertRaises(ValueError):
            e.trade(Trade(100,4500,1,"unknown"))

if __name__=="__main__":
    unittest.main()
