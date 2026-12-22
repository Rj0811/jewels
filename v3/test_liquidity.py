import unittest
from liquidity import Liquidity

def levels(*pairs):
    return [{"price":p,"size":q} for p,q in pairs]

class LiquidityTests(unittest.TestCase):
    def test_changes(self):
        e=Liquidity(1)
        e.ingest(100,levels((99,10),(98,5)),levels((101,10),(102,5)))
        e.ingest(101,levels((99,20),(98,5)),levels((101,5),(102,5)))
        s=e.snapshot(101)
        self.assertAlmostEqual(s["imbalance"],15/35)
        self.assertIn({"side":"bid","price":99.0,"displayed_size_change":10},s["changes"])
        self.assertEqual(len(s["heatmap"]),2)
    def test_stale_and_gap(self):
        e=Liquidity(1)
        e.ingest(100,levels((99,1)),levels((101,1)))
        self.assertFalse(e.snapshot(111)["fresh"])
        e.ingest(112,levels((99,2)),levels((101,1)))
        self.assertEqual(e.snapshot(112)["changes"],[])
    def test_crossed(self):
        e=Liquidity(1)
        with self.assertRaises(ValueError):
            e.ingest(100,levels((101,1)),levels((100,1)))
    def test_boundary(self):
        e=Liquidity(1)
        e.ingest(100,levels((99,1),(98,1)),levels((101,1),(102,1)))
        e.ingest(101,levels((99,1),(97,1)),levels((101,1),(102,1)))
        self.assertFalse(any(c["price"]==97 for c in e.snapshot(101)["changes"]))
