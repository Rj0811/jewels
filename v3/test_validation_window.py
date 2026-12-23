import unittest
from validate import validate

def candidate(t=100):
    return dict(kind="candidate",observed_ts=t,payload=dict(model="test",side="BUY",trigger_ts=t,observed_ts=t,entry_reference=100,target_reference=110,stop_reference=95))

def quote(t):
    return dict(kind="quote",observed_ts=t,payload=dict(bid=100,ask=100))

class ValidationWindowTests(unittest.TestCase):
    def test_delayed_timeout(self):
        events=[candidate(),quote(105),quote(110),quote(115),quote(119)]
        r=validate(events,cutoff=200,cost_points=.1,horizon=11,max_gap=5)
        self.assertEqual(r["partitions"]["development"]["overall"]["timeouts"],1)

    def test_boundary(self):
        r=validate([candidate()],cutoff=119,cost_points=0,horizon=11,max_gap=5)
        self.assertEqual(r["skipped_boundary"],1)
        self.assertEqual(r["partitions"]["development"]["overall"]["total"],0)

    def test_overlap(self):
        r=validate([candidate(),candidate(119)],cutoff=200,cost_points=0,horizon=11,max_gap=5)
        self.assertEqual(r["skipped_overlap"],1)

    def test_invalid_settings(self):
        with self.assertRaises(ValueError):
            validate([],cutoff=200,cost_points=-1)
