import unittest
from types import SimpleNamespace
import numpy as np
import pandas as pd
from run import exact_exit,allowed,verify
class RobustTests(unittest.TestCase):
    def setUp(self):
        self.x=pd.DataFrame(index=pd.date_range('2026-07-01',periods=60,freq='min',tz='UTC'))
    def test_protect3(self):
        p=(0,1,1,100.,95.)
        r=exact_exit(self.x,{0:np.array([100.,103.,100.]),1:np.array([110.])},p,'protect3')
        self.assertEqual(r['reason'],'early_ctc');self.assertEqual(r['exit'],100.)
        r=exact_exit(self.x,{0:np.array([100.,103.,105.,110.]),1:np.array([110.])},p,'protect3')
        self.assertEqual(r['reason'],'tp2');self.assertAlmostEqual(r['exit'],106.5)
    def test_no_progress_next_print(self):
        p=(0,15,1,100.,95.);t={k:np.array([100.,100.5]) for k in range(16)}
        t[10]=np.array([99.,110.]);r=exact_exit(self.x,t,p,'no_progress10')
        self.assertEqual(r['reason'],'no_progress');self.assertEqual(r['exit_index'],10);self.assertEqual(r['exit'],99.)
    def test_entry_filters(self):
        r=SimpleNamespace(flow=.12,body_atr=1.5,sweep_depth=.3,efficiency=.2,hour_bias=-1.)
        self.assertTrue(allowed('not_extended',r,self.x.index[0]));self.assertTrue(allowed('range',r,self.x.index[0]))
        self.assertFalse(allowed('london',r,self.x.index[0]));r.flow=.2;self.assertFalse(allowed('baseline',r,self.x.index[0]))
    def test_ohlc(self):
        x=pd.DataFrame({'open':[100.],'high':[102.],'low':[99.],'close':[101.]})
        verify(x,{0:np.array([100.,102.,99.,101.])})
        with self.assertRaises(ValueError):verify(x,{0:np.array([100.,103.,99.,101.])})
if __name__=='__main__':unittest.main()
