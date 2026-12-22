import unittest
from statistics_engine import replay, summarize

def candidate(side="BUY"):
    s=1 if side=="BUY" else -1
    return {"side":side,"observed_ts":100,"entry_reference":100,
            "target_reference":100+10*s,"stop_reference":100-5*s,"model":"test"}

def q(ts,bid,ask):
    return {"ts":ts,"bid":bid,"ask":ask}

class ReplayTests(unittest.TestCase):
    def test_target(self):
        r=replay(candidate(),[q(101,100,101),q(102,111,112)],cost_points=.5)
        self.assertEqual(r["status"],"target")
        self.assertEqual(r["net_points"],9.5)
        self.assertEqual(r["mae"],-1)
    def test_short_stop(self):
        r=replay(candidate("SELL"),[q(101,100,101),q(102,104,105)])
        self.assertEqual(r["status"],"stop")
        self.assertEqual(r["gross_points"],-5)
    def test_gap(self):
        r=replay(candidate(),[q(101,100,101),q(110,111,112)])
        self.assertEqual(r["status"],"censored")
    def test_timeout(self):
        r=replay(candidate(),[q(101,100,101),q(102,102,103)],horizon=1)
        self.assertEqual(r["status"],"timeout")
    def test_empty(self):
        self.assertIsNone(summarize([])["observed_target_rate"])
    def test_summary(self):
        r=replay(candidate(),[q(101,100,101),q(102,111,112)])
        s=summarize([r])
        self.assertEqual(s["observed_target_rate"],1)
        self.assertFalse(s["sample_minimum_met"])
        self.assertIsNone(s["live_probability"])
