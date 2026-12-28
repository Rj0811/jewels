import unittest
import pandas as pd
from run import Config, find_plan

class RetestTests(unittest.TestCase):
    def setUp(self):
        self.x = pd.DataFrame(dict(open=108., high=109., low=107., close=108., atr=1.),
                              index=pd.date_range('2026-11-02',periods=80,freq='min',tz='UTC'))
        self.end = self.x.index[-1] + pd.Timedelta(minutes=1)
        self.cfg = Config(5., 10, 'fixed5')
    def retest(self):
        self.x.iloc[1] = [102,104,101,103,1]
        self.x.iloc[2] = [103,104,102,103,1]
    def plan(self,cfg=None,d=1,a=100):
        return find_plan(self.x,0,d,a,cfg or self.cfg,self.end)
    def test_wait_for_confirmed_retest_then_open(self):
        self.retest()
        p,reason,res = self.plan()
        self.assertEqual((p,reason,res),((2,61,1,103.,98.),'retest',2))
    def test_original_anchor_invalidated(self):
        self.retest()
        self.x.iloc[1,self.x.columns.get_loc('low')] = 99.9
        self.assertEqual(self.plan(),(None,'anchor_invalidated',1))
    def test_next_open_outside_zone_no_fill(self):
        self.retest()
        self.x.iloc[2] = [106,107,105,106,1]
        self.assertEqual(self.plan()[1],'expired')
    def test_structural_stop_beyond_anchor(self):
        self.retest()
        p,reason,_ = self.plan(Config(5.,10,'structural'))
        self.assertEqual(reason,'retest')
        self.assertAlmostEqual(p[4],99.9)
    def test_structural_risk_cap(self):
        self.retest()
        self.x.iloc[2] = [105,106,104,105,1]
        self.assertIsNone(self.plan(Config(5.,10,'structural'))[0])
    def test_mandatory_retest_disallows_direct(self):
        self.x.iloc[0] = [102,104,101,103,1]
        self.x.iloc[1] = [103,104,102,103,1]
        self.assertEqual(self.plan()[1],'direct')
        self.assertEqual(self.plan(Config(5.,10,'fixed5',False))[1],'expired')
    def test_short_retest(self):
        self.retest()
        for col in ('open','close'):
            self.x[col] = 200-self.x[col]
        self.x['high'],self.x['low'] = 200-self.x['low'],200-self.x['high']
        p,reason,_=self.plan(d=-1)
        self.assertEqual((p,reason),((2,61,-1,97.,102.),'retest'))

if __name__ == '__main__':
    unittest.main()
