import unittest
from unittest.mock import patch
from journal import Journal
from runtime import Runtime

def trade(ts,price=100):
    return dict(type="trades",sy="X",t=int(ts*1000000),p=str(price),s=2,r="t")

class ReorderTests(unittest.TestCase):
    def test_reorder(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.handle(trade(100.3,102),100.5)
            r.handle(trade(100.1,101),100.6)
            self.assertEqual(len(list(j.replay("X"))),0)
            r.flush_trades(102)
            self.assertEqual([e["payload"]["price"] for e in j.replay("X")],[101,102])

    def test_equal_timestamps(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.handle(trade(100,101),100.2)
            r.handle(trade(100,102),100.3)
            r.flush_trades(102)
            self.assertEqual([e["payload"]["price"] for e in j.replay("X")],[101,102])

    def test_late(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.handle(trade(100),100.2)
            r.flush_trades(102)
            with self.assertRaisesRegex(ValueError,"reorder window"):
                r.handle(trade(99.9),102)

    def test_reset(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.handle(trade(100),100.2)
            with patch("runtime.time.time",return_value=100.3):
                r.reset()
            r.flush_trades(102)
            self.assertEqual([e["kind"] for e in j.replay("X")],["feed_reset"])

    def test_book_independent(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.handle(trade(100),100.2)
            r.handle(dict(type="l2_orderbook",symbol="X",timestamp=100.3,
                          buy=[dict(price=99,size=2)],sell=[dict(price=100,size=2)]),100.3)
            self.assertEqual([e["kind"] for e in j.replay("X")],["book"])
            r.flush_trades(102)
            self.assertEqual([e["kind"] for e in j.replay("X")],["book","trade"])

    def test_candle_boundary(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.handle(trade(100),100.2)
            r.flush_trades(102)
            r.handle(trade(120.1,102),120.3)
            r.handle(trade(119.9,101),120.4)
            r.flush_trades(122)
            r.handle(trade(180.1,103),180.3)
            r.handle(trade(179.9,104),180.4)
            r.flush_trades(182)
            bars=[e for e in j.replay("X") if e["kind"]=="bar"]
            self.assertEqual(len(bars),1)
            self.assertEqual(bars[0]["exchange_ts"],120)
            self.assertEqual(bars[0]["payload"]["open"],102)
            self.assertEqual(bars[0]["payload"]["close"],104)
