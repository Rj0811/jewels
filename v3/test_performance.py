import unittest
from performance import summarize_paper

def exit_row(key,ts,points,reason="target"):
    return dict(candidate_id=key,exit_ts=ts,net_points=points,net=points*2,reason=reason)
class PerformanceTests(unittest.TestCase):
    def test_empty(self):
        r=summarize_paper([])
        self.assertIsNone(r["objective_rate_active_exit_days"])
        self.assertIsNone(r["live_probability"])
    def test_daily_net(self):
        r=summarize_paper([exit_row("a",100,12),exit_row("b",200,-3,"stop"),exit_row("c",86500,10)])
        self.assertEqual(r["objective_days"],1)
        self.assertEqual(r["objective_rate_active_exit_days"],.5)
        self.assertEqual(r["net_points"],19)
        self.assertEqual(r["net_account_units"],38)
    def test_duplicate(self):
        p=exit_row("a",100,10)
        with self.assertRaises(ValueError):
            summarize_paper([p,p])
