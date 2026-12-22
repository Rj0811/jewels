import unittest
from decimal import Decimal
from journal import Journal
from test_paper import ledger, candidate, quote
from paper import Paper

def book(bid,ask,bqty=20,aqty=20):
    return {"buy":[{"price":bid,"size":bqty}],"sell":[{"price":ask,"size":aqty}]}

class ExecutionIntegrationTests(unittest.TestCase):
    def enter(self,j):
        p=ledger(j)
        self.assertTrue(p.consider(candidate(),quote(),100,book=book(99.5,100))["allowed"])
        self.assertEqual(p.position["quantity"],9)
        return p

    def test_entry_insufficient_depth(self):
        with Journal(":memory:") as j:
            p=ledger(j)
            self.assertFalse(p.consider(candidate(),quote(),100,book=book(99.5,100,20,2))["allowed"])
            self.assertIsNone(p.position)

    def test_latency_and_latched_stop(self):
        with Journal(":memory:") as j:
            p=self.enter(j)
            self.assertIsNone(p.quote(quote(101,94,95),101,book=book(94,95)))
            self.assertEqual(p.position["pending_exit"],"stop")
            p=ledger(j)
            self.assertIsNone(p.quote(quote(101.1,99,100),101.1,book=book(99,100)))
            r=p.quote(quote(101.3,99,100),101.3,book=book(99,100))
            self.assertEqual(r["reason"],"stop")
            self.assertAlmostEqual(r["net"],-9.9)

    def test_partial_restart_and_duplicate(self):
        with Journal(":memory:") as j:
            p=self.enter(j)
            p.quote(quote(101,94,95),101,book=book(94,95))
            self.assertIsNone(p.quote(quote(102,94,95),102,book=book(94,95,4)))
            self.assertEqual(Decimal(p.position["remaining"]),Decimal("5"))
            p=ledger(j)
            self.assertEqual(Decimal(p.position["remaining"]),Decimal("5"))
            self.assertIsNone(p.quote(quote(102,94,95),102,book=book(94,95,4)))
            self.assertEqual(Decimal(p.position["remaining"]),Decimal("5"))
            r=p.quote(quote(103,96,97),103,book=book(96,97,5))
            self.assertEqual(r["reason"],"stop")
            self.assertEqual(len(r["exit_legs"]),2)
            self.assertAlmostEqual(r["exit"],(4*94+5*96)/9)
            self.assertAlmostEqual(r["net"],-44.9)
            p=ledger(j)
            self.assertIsNone(p.position)
            self.assertEqual(len(p.closed),1)

    def test_pending_exit_without_book(self):
        with Journal(":memory:") as j:
            p=self.enter(j)
            p.quote(quote(101,94,95),101)
            self.assertIsNone(p.quote(quote(102,99,100),102))
            self.assertEqual(p.position["pending_exit"],"stop")
            self.assertEqual(p.quote(quote(103,99,100),103,book=book(99,100))["reason"],"stop")

    def test_dynamic_fee_exit(self):
        with Journal(":memory:") as j:
            p=Paper(j,"X",equity=10000,point_value=1,quantity_step=1,min_quantity=1,max_quantity=100,cost_per_unit=.1,linear_fee_rate=.001)
            self.assertTrue(p.consider(candidate(),quote(),100)["allowed"])
            r=p.quote(quote(101,112,113),101)
            self.assertAlmostEqual(r["realized_cost_per_unit"],.212)
            self.assertAlmostEqual(r["net"],(12-.212)*r["quantity"])

    def test_stale_candidate(self):
        with Journal(":memory:") as j:
            p=ledger(j)
            self.assertFalse(p.consider(candidate(),quote(106),106,book=book(99.5,100))["allowed"])
            self.assertIsNone(p.position)
