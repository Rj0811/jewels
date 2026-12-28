import unittest
import numpy as np
from run import stopped_path

class TestPath(unittest.TestCase):
    def test_recovery_after_stop(self):
        p=stopped_path(np.array([0,2,-5.1,6,-8]),-4)
        self.assertEqual(p['mfe'],2)
        self.assertEqual(p['mae'],5.1)
        self.assertEqual(p['stop_offset'],2)
        self.assertTrue(p['recovery_tp1'])
        self.assertTrue(p['anchor_breached_at_stop'])
        self.assertEqual(p['horizon_mae'],8)
    def test_not_recovered(self):
        p=stopped_path(np.array([0,-1,-5,-3]),-5)
        self.assertFalse(p['recovery_entry'])
        self.assertFalse(p['recovery_tp1'])
    def test_reject_tp1_before_initial_stop(self):
        with self.assertRaises(ValueError):
            stopped_path(np.array([0,5,-5]),-4)
    def test_missing_stop(self):
        with self.assertRaises(ValueError):
            stopped_path(np.array([0,-4,2]),-4)
if __name__=='__main__':unittest.main()
