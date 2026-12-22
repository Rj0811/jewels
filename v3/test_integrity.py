import unittest
from journal import Journal
from runtime import Runtime

def trade(ts,price=100,size=1):
    return dict(symbol="X",type="all_trades",timestamp=ts,buyer_role="taker",trade_id=str(ts),price=price,size=size)

class IntegrityTests(unittest.TestCase):
    def test_off_tick_not_recorded(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",.5)
            with self.assertRaises(ValueError):
                r.handle(trade(100,100.1),100)
            self.assertEqual(list(j.replay("X")),[])
    def test_future(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            with self.assertRaises(ValueError):
                r.handle(trade(101),100)
    def test_out_of_order(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.handle(trade(100),100)
            with self.assertRaises(ValueError):
                r.handle(trade(99),101)
            self.assertEqual(len(list(j.replay("X"))),1)
    def test_book_gap(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.handle(dict(symbol="X",type="l2_orderbook",timestamp=100,buy=[dict(price=99,size=1)],sell=[dict(price=101,size=1)]),100)
            with self.assertRaises(ValueError):
                r.handle(trade(111),111)
