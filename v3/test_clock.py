import unittest
from clock import market_time, ClockMonitor

class ClockTests(unittest.TestCase):
    def test_normal(self):
        self.assertEqual(market_time(99,100)["effective_ts"],99)

    def test_small_future(self):
        r=market_time(100.004,100)
        self.assertTrue(r["future_within_tolerance"])
        self.assertEqual(r["effective_ts"],100)

    def test_boundary(self):
        self.assertEqual(market_time(100.25,100)["effective_ts"],100)
        self.assertEqual(market_time(70,100)["signed_age"],30)

    def test_excess_future(self):
        with self.assertRaises(ValueError):
            market_time(100.251,100)

    def test_stale(self):
        with self.assertRaises(ValueError):
            market_time(69.999,100)

    def test_nonfinite(self):
        for value in (float("nan"),float("inf"),float("-inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                market_time(value,100)

    def test_clock_jump(self):
        c=ClockMonitor()
        c.observe(100,10)
        self.assertAlmostEqual(c.observe(101.01,11),.01)
        with self.assertRaises(ValueError):
            c.observe(103,12)
        c.reset()
        self.assertEqual(c.observe(103,12),0)
        with self.assertRaises(ValueError):
            c.observe(104,11)

    def test_original_preserved(self):
        r=market_time(100.125,100)
        self.assertEqual(r["exchange_ts"],100.125)
        self.assertEqual(r["receipt_ts"],100)
        self.assertEqual(r["signed_age"],-.125)
