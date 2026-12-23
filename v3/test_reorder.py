import unittest
from unittest.mock import patch
from journal import Journal
from runtime import Runtime

BASE=1800000000

def trade(ts,price=100):
    return dict(type="trades",sy="X",t=round((BASE+ts)*1000000),p=str(price),s=2,r="t")

class ReorderTests(unittest.TestCase):
    def test_reorder(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1,trade_window=1)
            r.handle(trade(100.3,102),BASE+100.5)
            r.handle(trade(100.1,101),BASE+100.6)
            self.assertEqual(len(list(j.replay("X"))),0)
            r.flush_trades(BASE+102)
            self.assertEqual([e["payload"]["price"] for e in j.replay("X")],[101,102])

    def test_equal_timestamps(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1,trade_window=1)
            r.handle(trade(100,101),BASE+100.2)
            r.handle(trade(100,102),BASE+100.3)
            r.flush_trades(BASE+102)
            self.assertEqual([e["payload"]["price"] for e in j.replay("X")],[101,102])

    def test_late(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1,trade_window=1)
            r.handle(trade(100),BASE+100.2)
            r.flush_trades(BASE+102)
            with self.assertRaisesRegex(ValueError,"reorder window"):
                r.handle(trade(99.9),BASE+102)

    def test_reset(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1,trade_window=1)
            r.handle(trade(100),BASE+100.2)
            with patch("runtime.time.time",return_value=BASE+100.3):
                r.reset()
            r.flush_trades(BASE+102)
            self.assertEqual([e["kind"] for e in j.replay("X")],["feed_reset"])

    def test_book_independent(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1,trade_window=1)
            r.handle(trade(100),BASE+100.2)
            r.handle(dict(type="l2_orderbook",symbol="X",timestamp=BASE+100.3,
                          buy=[dict(price=99,size=2)],sell=[dict(price=100,size=2)]),BASE+100.3)
            self.assertEqual([e["kind"] for e in j.replay("X")],["book"])
            r.flush_trades(BASE+102)
            self.assertEqual([e["kind"] for e in j.replay("X")],["book","trade"])

    def test_candle_boundary(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1,trade_window=1)
            r.handle(trade(100),BASE+100.2)
            r.flush_trades(BASE+102)
            r.handle(trade(120.1,102),BASE+120.3)
            r.handle(trade(119.9,101),BASE+120.4)
            r.flush_trades(BASE+122)
            r.handle(trade(180.1,103),BASE+180.3)
            r.handle(trade(179.9,104),BASE+180.4)
            r.flush_trades(BASE+182)
            bars=[e for e in j.replay("X") if e["kind"]=="bar"]
            self.assertEqual(len(bars),1)
            self.assertEqual(bars[0]["exchange_ts"],BASE+120)
            self.assertEqual(bars[0]["payload"]["open"],102)
            self.assertEqual(bars[0]["payload"]["close"],104)

    def test_delayed_trade_default_window(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.handle(trade(100.34,102),BASE+100.5)
            r.flush_trades(BASE+101.4)
            r.handle(trade(100,101),BASE+101.72)
            r.flush_trades(BASE+103)
            events=list(j.replay("X"))
            self.assertEqual([e["payload"]["price"] for e in events],[101,102])
            self.assertAlmostEqual(events[0]["payload"]["source_received_ts"],BASE+101.72)
    def test_invalid_window(self):
        with Journal(":memory:") as j:
            with self.assertRaises(ValueError):
                Runtime(j,"X",1,trade_window=0)
