import unittest
import numpy as np
from sweep_break import confirmation
class TestBreak(unittest.TestCase):
    def test_break_and_hold(self):
        o=np.array([100.,100.,103.,104.,105.,105.]);h=np.array([102.,104.,105.,105.,106.,106.]);l=np.array([98.,99.,102.,103.,104.,104.]);c=np.array([101.,103.,104.,104.,105.,105.])
        self.assertEqual(confirmation(o,h,l,c,0,1,'break'),(1,1))
        self.assertEqual(confirmation(o,h,l,c,0,1,'hold'),(2,1))
        c[2]=101.
        self.assertIsNone(confirmation(o,h,l,c,0,1,'hold'))
    def test_midpoint_not_break(self):
        o=np.array([100.,100.,100.,100.,100.]);h=np.array([104.,103.,103.,103.,103.]);l=np.array([98.,99.,99.,99.,99.]);c=np.array([102.,102.,102.,102.,102.])
        self.assertEqual(confirmation(o,h,l,c,0,1,'midpoint'),(1,1))
        self.assertIsNone(confirmation(o,h,l,c,0,1,'break'))
    def test_anchor_and_mirror(self):
        o=np.array([100.,100.,103.,104.,105.]);h=np.array([102.,104.,105.,105.,106.]);l=np.array([98.,99.,102.,103.,104.]);c=np.array([101.,103.,104.,104.,105.])
        self.assertEqual(confirmation(-o,-l,-h,-c,0,-1,'hold'),(2,1))
        l[1]=97.
        self.assertIsNone(confirmation(o,h,l,c,0,1,'break'))
if __name__=='__main__':unittest.main()
