import unittest
from strategy import evaluate
from risk import assess

def setup(**overrides):
    args=dict(now=100,quote=dict(bid=99.5,ask=100,ts=100),
        regime=dict(regime="bullish_trend",volatility="normal"),
        structure=dict(ready=True,bias="bullish",events=[dict(kind="BOS",direction="bullish",ts=99)]),
        flow=dict(delta_fraction=.5,buy_stacks=[1],sell_stacks=[]),
        evidence=dict(ready=True),auction=dict(val=98,vah=102),
        liquidity=dict(fresh=True,imbalance=.2),alignment="bullish")
    args.update(overrides)
    return evaluate(**args)

class StrategyTests(unittest.TestCase):
    def test_candidate_is_not_execution(self):
        r=setup()
        self.assertEqual(r["decision"],"WAIT")
        self.assertFalse(r["candidate"]["executable"])
        self.assertIsNone(r["probability"])
    def test_cost_rejection(self):
        self.assertIsNone(setup(cost_points=.1)["candidate"])
    def test_stale_quote(self):
        self.assertIsNone(setup(now=106)["candidate"])
    def test_disagreement(self):
        self.assertIsNone(setup(alignment="bearish")["candidate"])
    def test_risk_consistency(self):
        c=setup(stop=4,cost_points=.1)["candidate"]
        self.assertIsNotNone(c)
        r=assess(candidate=c,quote=dict(bid=99.5,ask=100,ts=100),now=100,
            equity=10000,day_start_equity=10000,realized_net=0,realized_points=0,
            trades_today=0,consecutive_losses=0,last_exit_ts=None,open_position=False,
            point_value=1,quantity_step=1,min_quantity=1,max_quantity=100,cost_per_unit=.1)
        self.assertTrue(r["allowed"])
