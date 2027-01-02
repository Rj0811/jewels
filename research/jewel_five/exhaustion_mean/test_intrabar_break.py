import unittest
import numpy as np
from intrabar_break import first_cross,execute_intrabar
class TestIntrabar(unittest.TestCase):
    def setUp(self):
        self.p=dict(sweep=0,d=1,anchor=98.,break_level=102.,level=99.,minutes=[1,2])
        self.means=np.array([110.,110.,110.])
    def test_first_cross(self):
        p,reason=first_cross(self.p,{1:np.array([100.,102.,102.1,101.]),2:np.array([105.])},self.means)
        self.assertEqual(reason,'eligible');self.assertEqual(p['offset'],2);self.assertEqual(p['entry'],102.1)
    def test_anchor_breach_first(self):
        q,r=first_cross(self.p,{1:np.array([100.,97.,103.]),2:np.array([104.])},self.means)
        self.assertIsNone(q);self.assertEqual(r,'anchor_breached')
    def test_bad_fill_not_retried(self):
        q,r=first_cross(self.p,{1:np.array([100.,104.,102.1]),2:np.array([103.])},self.means)
        self.assertIsNone(q);self.assertEqual(r,'anchor_distance')
    def test_short(self):
        p=dict(self.p,d=-1,anchor=-98.,break_level=-102.,level=-99.)
        q,r=first_cross(p,{1:np.array([-100.,-102.25]),2:np.array([-105.])},-self.means)
        self.assertEqual(r,'eligible');self.assertEqual(q['entry'],-102.25)
    def test_post_fill_only_and_stop(self):
        p=dict(sweep=0,d=1,anchor=98.,break_level=102.,level=99.,e=1,offset=2,entry=102.1,last=1,anchor_risk=4.1)
        tape={1:np.array([97.,110.,102.1,98.,107.1,112.1])}
        a=execute_intrabar(p,tape,'intrabar_fixed_stop');b=execute_intrabar(p,tape,'intrabar_sweep_stop')
        self.assertEqual(a['reason'],'tp2');self.assertAlmostEqual(a['gross'],6.5)
        self.assertEqual(b['reason'],'stop');self.assertAlmostEqual(b['gross'],-4.1)
if __name__=='__main__':unittest.main()
