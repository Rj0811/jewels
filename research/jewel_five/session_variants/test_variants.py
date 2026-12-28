import unittest
import numpy as np
import pandas as pd
from run import fvg_at,round_limit,play,features,VARIANTS
class Tests(unittest.TestCase):
    def setUp(self):
        self.x=pd.DataFrame(index=pd.date_range('2026-11-02 07:00',periods=70,freq='min',tz='UTC'))
        self.p=dict(signal=0,sweep=0,side=1,limit=100.,session='london',level_type='asia',sweep_depth=2.,flow_type='flip',stop_points=2.5,target2=9.)
    def test_gap_causal(self):
        x=pd.DataFrame({'high':[100.,103.,105.,104.], 'low':[99.,101.,102.,99.]})
        self.assertIsNone(fvg_at(x,0,1,1))
        self.assertEqual(fvg_at(x,0,2,1),101.)
        self.assertIsNone(fvg_at(x,0,3,1))
    def test_bear_gap(self):
        x=pd.DataFrame({'high':[105.,103.,100.], 'low':[104.,102.,99.]})
        self.assertEqual(fvg_at(x,0,2,-1),102.)
    def test_atr_stop(self):
        q,_=play(self.x,self.p,{1:np.array([99.99,97.4])})
        self.assertEqual(q['reason'],'stop');self.assertAlmostEqual(q['exit'],97.4)
    def test_variable_target(self):
        q,_=play(self.x,self.p,{1:np.array([99.99,105.,109.])})
        self.assertTrue(q['tp2']);self.assertAlmostEqual(q['exit'],106.2)
    def test_short(self):
        q,_=play(self.x,dict(self.p,side=-1),{1:np.array([100.01,95.,91.])})
        self.assertAlmostEqual(q['exit'],93.8)
    def test_tick_rounding(self):
        self.assertEqual(round_limit(100.005,1),100.);self.assertEqual(round_limit(100.005,-1),100.01)
    def test_one_factor(self):
        from dataclasses import asdict
        b=asdict(VARIANTS[0]);b.pop('name')
        for v in VARIANTS[1:]:
            z=asdict(v);z.pop('name');self.assertEqual(sum(z[k]!=b[k] for k in b),1)
if __name__=='__main__':unittest.main()
