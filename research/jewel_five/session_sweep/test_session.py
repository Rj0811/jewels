import unittest
import numpy as np
import pandas as pd
from run import play,session,STOP,TP1,TP2
class SessionTests(unittest.TestCase):
    def setUp(self):
        self.x=pd.DataFrame(index=pd.date_range('2026-11-02 07:00',periods=70,freq='min',tz='UTC'))
        self.p=dict(signal=0,sweep=0,side=1,limit=100.,session='london',level_type='asia',sweep_depth=2.,flow_type='flip')
    def test_session(self):
        self.assertEqual(session(pd.Timestamp('2026-11-02 07:00',tz='UTC')),'london')
        self.assertEqual(session(pd.Timestamp('2026-11-02 10:30',tz='UTC')),'')
        self.assertEqual(session(pd.Timestamp('2026-11-02 13:00',tz='UTC')),'overlap')
        self.assertEqual(session(pd.Timestamp('2026-11-07 13:00',tz='UTC')),'')
    def test_take_70_then_runner(self):
        t,_=play(self.x,self.p,{1:np.array([100.,99.99,105.,110.])})
        self.assertTrue(t['tp2'])
        self.assertAlmostEqual(t['exit'],106.5)
    def test_ctc_after_partial(self):
        t,_=play(self.x,self.p,{1:np.array([99.99,105.,100.0236])})
        self.assertTrue(t['tp1']);self.assertEqual(t['reason'],'ctc')
        self.assertAlmostEqual(t['exit'],103.50708)
    def test_limit_touch_not_fill(self):
        t,k=play(self.x,self.p,{i:np.array([100.]) for i in range(1,6)})
        self.assertIsNone(t);self.assertEqual(k,5)
    def test_short_mirror(self):
        p=dict(self.p,side=-1)
        t,_=play(self.x,p,{1:np.array([100.01,95.,90.])})
        self.assertAlmostEqual(t['exit'],93.5)
    def test_gap_stop(self):
        t,_=play(self.x,self.p,{1:np.array([96.])})
        self.assertEqual(t['reason'],'stop');self.assertEqual(t['exit'],96.)
if __name__=='__main__':unittest.main()
