import unittest
from reprice import fee_points,reprice,curve,FEE_BPS,build
from pathlib import Path
class TestReprice(unittest.TestCase):
    def test_fee(self):
        self.assertAlmostEqual(FEE_BPS,1.18)
        self.assertAlmostEqual(fee_points(3584.87,3589.87),.84661932)
    def test_baseline(self):
        r=reprice(71.1,-74.919,101)
        self.assertAlmostEqual(r['delta_net_points'],-15.051,places=3)
    def test_schedule(self):
        with self.assertRaises(ValueError):curve({'0':{'trades':1,'net_points':1},'2':{'trades':2,'net_points':0}})
    def test_all_sources(self):
        rows=build(Path(__file__).resolve().parent.parent)['rows']
        self.assertGreater(len(rows),40)
        self.assertEqual(len([r for r in rows if r['strategy']=='v2' and r['period']=='holdout']),1)
if __name__=='__main__':unittest.main()
