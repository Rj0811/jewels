import unittest
from journal import Journal
from runtime import Runtime

class RuntimeTests(unittest.TestCase):
    def test_trade_and_candle(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            for i,ts in enumerate((100,121,181)):
                r.handle(dict(symbol="X",type="all_trades",timestamp=ts,
                              buyer_role="taker",trade_id=i,price=100,size=2),ts)
            events=list(j.replay("X"))
            bars=[e for e in events if e["kind"]=="bar"]
            self.assertEqual(len(bars),1)
            self.assertEqual(bars[0]["exchange_ts"],120)
            self.assertEqual(len(r.pipeline.bars[60]),1)
    def test_duplicate(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            msg=dict(symbol="X",type="all_trades",timestamp=100,
                     buyer_role="maker",trade_id=1,price=100,size=2)
            r.handle(msg,100)
            r.handle(msg,101)
            self.assertEqual(len(list(j.replay("X"))),1)
            self.assertEqual(r.pipeline.engine.trades[0].side,"sell")
