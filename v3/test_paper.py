import unittest
from journal import Journal
from paper import Paper

def ledger(j):
    return Paper(j,"X",equity=10000,point_value=1,quantity_step=1,
                 min_quantity=1,max_quantity=100,cost_per_unit=.1)
def candidate():
    return dict(model="test",side="BUY",trigger_ts=99,observed_ts=100,
                stop_reference=95,target_reference=112)
def quote(ts=100,bid=99.5,ask=100):
    return dict(ts=ts,bid=bid,ask=ask)

class PaperTests(unittest.TestCase):
    def test_recovery_and_exit(self):
        with Journal(":memory:") as j:
            p=ledger(j)
            self.assertTrue(p.consider(candidate(),quote(),100)["allowed"])
            p=ledger(j)
            self.assertEqual(p.position["quantity"],9)
            result=p.quote(quote(101,112,113),101)
            self.assertEqual(result["reason"],"target")
            self.assertAlmostEqual(result["net"],107.1)
            p=ledger(j)
            self.assertIsNone(p.position)
            self.assertEqual(len(p.closed),1)
    def test_duplicate(self):
        with Journal(":memory:") as j:
            p=ledger(j)
            p.consider(candidate(),quote(),100)
            self.assertFalse(p.consider(candidate(),quote(),100)["allowed"])
    def test_stale_exit(self):
        with Journal(":memory:") as j:
            p=ledger(j)
            p.consider(candidate(),quote(),100)
            self.assertIsNone(p.quote(quote(101,94,95),110))
            self.assertIsNotNone(p.position)
    def test_stop(self):
        with Journal(":memory:") as j:
            p=ledger(j)
            p.consider(candidate(),quote(),100)
            r=p.quote(quote(101,94,95),101)
            self.assertEqual(r["reason"],"stop")
            self.assertAlmostEqual(r["net"],-54.9)
