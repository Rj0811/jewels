import unittest
from unittest.mock import patch
from journal import Journal
from runtime import Runtime
from test_paper import ledger, candidate

class RuntimeExecutionTests(unittest.TestCase):
    def setup_runtime(self,j):
        p=ledger(j)
        r=Runtime(j,"X",1,paper=p,stop=4)
        self.book(r,100,99,100)
        # Inject the pending state produced by the signal loop.
        r.pending_entry=(candidate(),100.25)
        return r,p

    def book(self,r,ts,bid,ask,qty=20):
        r.handle(dict(symbol="X",type="l2_orderbook",timestamp=ts,
                      buy=[dict(price=bid,size=20)],
                      sell=[dict(price=ask,size=qty)]),ts)

    def test_wait_then_execute(self):
        with Journal(":memory:") as j:
            r,p=self.setup_runtime(j)
            self.book(r,100.1,99,100)
            self.assertIsNone(p.position)
            self.assertIsNotNone(r.pending_entry)
            self.book(r,100.3,99,100)
            self.assertIsNotNone(p.position)
            self.assertIsNone(r.pending_entry)
            self.book(r,101,99,100)
            self.assertEqual(sum(e["kind"]=="paper_entry" for e in j.replay("X")),1)

    def test_expiry(self):
        with Journal(":memory:") as j:
            r,p=self.setup_runtime(j)
            self.book(r,106,99,100)
            self.assertIsNone(r.pending_entry)
            self.assertIsNone(p.position)

    def test_reset_cancels(self):
        with Journal(":memory:") as j:
            r,p=self.setup_runtime(j)
            with patch("runtime.time.time",return_value=100.1):
                r.reset()
            self.assertIsNone(r.pending_entry)
            self.book(r,101,99,100)
            self.assertIsNone(p.position)

    def test_reassess_price(self):
        with Journal(":memory:") as j:
            r,p=self.setup_runtime(j)
            self.book(r,101,103,104)
            self.assertIsNone(p.position)
            self.assertIsNone(r.pending_entry)
            self.assertTrue(any(e["kind"]=="risk" and not e["payload"]["allowed"] for e in j.replay("X")))

    def test_reassess_depth(self):
        with Journal(":memory:") as j:
            r,p=self.setup_runtime(j)
            self.book(r,101,99,100,qty=1)
            self.assertIsNone(p.position)
            self.assertIsNone(r.pending_entry)
