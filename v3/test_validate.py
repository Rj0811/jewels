import unittest
from validate import validate

def candidate(t):
    return dict(kind="candidate",observed_ts=t,payload=dict(model="test",side="BUY",trigger_ts=t-1,observed_ts=t,entry_reference=100,target_reference=110,stop_reference=95))
def quote(t,bid,ask):
    return dict(kind="quote",observed_ts=t,payload=dict(bid=bid,ask=ask))
class ValidationTests(unittest.TestCase):
    def test_holdout_and_cost(self):
        events=[candidate(100),quote(101,99,100),quote(102,110,111),candidate(200),quote(201,99,100),quote(202,94,95)]
        r=validate(events,cutoff=150,cost_points=.5,horizon=10)
        self.assertEqual(r["partitions"]["development"]["overall"]["mean_net_points"],9.5)
        self.assertEqual(r["partitions"]["holdout"]["overall"]["mean_net_points"],-6.5)
        self.assertIsNone(r["live_probability"])
    def test_reset_censors(self):
        r=validate([candidate(100),quote(101,99,100),dict(kind="feed_reset",observed_ts=102,payload={})],cutoff=50,cost_points=0,horizon=10)
        self.assertEqual(r["partitions"]["holdout"]["overall"]["censored"],1)
    def test_boundary_embargo(self):
        r=validate([candidate(100)],cutoff=105,cost_points=0,horizon=10)
        self.assertEqual(r["partitions"]["development"]["overall"]["total"],0)
