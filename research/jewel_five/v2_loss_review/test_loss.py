import unittest
import numpy as np
import pandas as pd
from run import execute,context,Config

class Tests(unittest.TestCase):
    def setUp(self):
        self.x=pd.DataFrame(dict(open=100.,high=101.,low=99.,close=100.,atr=1.,flow=.1,depth=.1,
          volume_ratio=1.,oi_change=.001,hi60=101.,lo60=99.),
          index=pd.date_range("2026-11-02",periods=80,freq="min",tz="UTC"))
        self.p=(0,59,1,100.,95.)
    def test_ctc_after_three_raw(self):
        t=execute(self.x,self.p,Config("ctc3",management="ctc3"),{0:np.array([100.,103.,100.04])})
        self.assertTrue(t["protection_activated"]);self.assertEqual(t["reason"],"protected_stop")
        self.assertAlmostEqual(t["exit"],100.04)
    def test_target_after_activation(self):
        t=execute(self.x,self.p,Config("ctc3",management="ctc3"),{0:np.array([100.,105.])})
        self.assertTrue(t["tp1"])
        self.assertEqual(t["exit"],105.)
    def test_no_progress_uses_next_open(self):
        self.x.iloc[:6,self.x.columns.get_loc("high")]=100.5
        self.x.iloc[:5,self.x.columns.get_loc("close")]=98.5
        self.x.iloc[5,self.x.columns.get_loc("open")]=98.
        t=execute(self.x,self.p,Config("early",management="no_progress"))
        self.assertEqual(t["exit_index"],5)
        self.assertEqual(t["exit"],98.)
    def test_context_prefix(self):
        s=np.ones(len(self.x),int)
        pd.testing.assert_frame_equal(context(self.x,s).iloc[:70],context(self.x.iloc[:70],s[:70]))
if __name__=="__main__":unittest.main()
