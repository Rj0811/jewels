import unittest
from risk import assess

def check(**overrides):
    args=dict(candidate={"side":"BUY","stop_reference":95,"target_reference":112},
              quote={"bid":99.5,"ask":100,"ts":100},now=100,equity=10000,
              day_start_equity=10000,realized_net=0,realized_points=0,
              trades_today=0,consecutive_losses=0,last_exit_ts=None,
              open_position=False,point_value=1,quantity_step=1,
              min_quantity=1,max_quantity=100,cost_per_unit=.1)
    args.update(overrides)
    return assess(**args)

class RiskTests(unittest.TestCase):
    def test_size(self):
        r=check()
        self.assertTrue(r["allowed"])
        self.assertEqual(r["quantity"],9)
        self.assertLessEqual(r["estimated_loss"],50)
    def test_daily_loss(self):
        self.assertFalse(check(realized_net=-100)["allowed"])
    def test_profit_lock(self):
        self.assertFalse(check(realized_points=10)["allowed"])
    def test_cooldown(self):
        self.assertFalse(check(last_exit_ts=99)["allowed"])
    def test_position(self):
        self.assertFalse(check(open_position=True)["allowed"])
    def test_cost_adjusted_ratio(self):
        self.assertFalse(check(candidate={"side":"BUY","stop_reference":95,"target_reference":110})["allowed"])
    def test_stale(self):
        self.assertFalse(check(now=106)["allowed"])
    def test_remaining_budget(self):
        self.assertEqual(check(realized_net=-90)["quantity"],1)
