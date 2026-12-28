import unittest
from unittest.mock import patch
import numpy as np
import pandas as pd
from run import execute,quality,filters,cost_curve

class QualityTests(unittest.TestCase):
    def setUp(self):
        self.x=pd.DataFrame(dict(open=100.,close=100.,high=101.,low=99.,atr=1.),
            index=pd.date_range('2026-11-02',periods=8,freq='min',tz='UTC'))
    def test_stop_first_raw(self):
        p=(1,2,1,100.,95.)
        t=execute(self.x,p,7.5,{1:np.array([100.,94.8,108.])})
        self.assertEqual(t['reason'],'stop')
        self.assertAlmostEqual(t['exit'],94.8)
    def test_target_increased(self):
        p=(1,2,1,100.,95.)
        tape={1:np.array([100.,105.,104.]),2:np.array([104.,108.])}
        self.assertEqual(execute(self.x,p,5.,tape)['exit_index'],1)
        t=execute(self.x,p,7.5,tape)
        self.assertEqual(t['exit_index'],2)
        self.assertEqual(t['exit'],107.5)
    def test_short_target(self):
        p=(1,2,-1,100.,105.)
        self.assertEqual(execute(self.x,p,10.,{1:np.array([100.,89.])})['exit'],90.)
    def test_regime_from_previous_bar(self):
        sig=np.ones(len(self.x),int)
        r=pd.DataFrame(dict(route=['range','trend']*4,bull=[False,True]*4,bear=False,efficiency=.2),index=self.x.index)
        with patch('run.context',return_value=pd.DataFrame(index=self.x.index)),patch('run.classify_regime',return_value=r):
            q=quality(self.x,sig)
        self.assertEqual(q.route.iloc[1],'range')
        self.assertEqual(q.route.iloc[2],'trend')
        self.assertTrue(q.prior_trend_aligned.iloc[2])
        self.assertFalse(q.prior_trend_aligned.iloc[1])
    def test_strength_buckets(self):
        q=pd.DataFrame(dict(body_atr=[.8,1.5,2.5],wick_ratio=.1,penetration=.5,route='range',prior_trend_aligned=False))
        m=filters(q)
        for j,name in enumerate(['moderate_body','strong_body','extended_body']):
            self.assertEqual(np.flatnonzero(m[name]).tolist(),[j])
    def test_break_even_calculation(self):
        t=pd.DataFrame([execute(self.x,(1,2,1,100.,95.),5.,{1:np.array([100.,105.])})])
        self.assertAlmostEqual(cost_curve(t)['break_even_bps_per_side'],10000*5/205,places=4)
if __name__=='__main__':unittest.main()
