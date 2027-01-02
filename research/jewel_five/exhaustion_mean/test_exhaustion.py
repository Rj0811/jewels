import unittest
import numpy as np
import pandas as pd
from run import indicators,confirm,execute,allowed,replay,verify_ohlc

class TestExhaustion(unittest.TestCase):
    def test_mean_no_lookahead(self):
        i=pd.date_range('2026-11-02',periods=5,freq='min',tz='UTC')
        x=pd.DataFrame({'high':[2.,3.,4.,5.,6.],'low':[0.,1.,2.,3.,4.],'close':[1.,2.,3.,4.,5.],'volume':1.,'taker_buy_volume':.6},index=i)
        z=indicators(x);self.assertEqual(z['mean'].iloc[3],2.)
        x.iloc[3:,0]=1000;self.assertEqual(indicators(x)['mean'].iloc[3],2.)
    def test_confirm_and_anchor(self):
        i=pd.date_range('2026-11-02 07:00',periods=80,freq='min',tz='UTC')
        x=pd.DataFrame({'open':100.,'high':102.,'low':99.,'close':101.5},index=i)
        z=pd.DataFrame({'mean':107.},index=i)
        start,end=pd.Timestamp('2026-11-02',tz='UTC'),pd.Timestamp('2026-11-03',tz='UTC')
        p,r=confirm(x,z,1,1,98.,start,end);self.assertEqual(r,'confirmed');self.assertEqual(p['e'],3)
        x.loc[i[2],'low']=97.;self.assertEqual(confirm(x,z,1,1,98.,start,end)[1],'anchor_breached')
    def test_exact_path_stop_and_tp(self):
        p=dict(e=0,last=2,d=1,entry=100.)
        r=execute(p,{0:np.array([100.,95.,110.]),1:np.array([100.]),2:np.array([100.])})
        self.assertEqual(r['reason'],'stop');self.assertEqual(r['gross'],-5.)
        r=execute(p,{0:np.array([100.,105.,110.]),1:np.array([100.]),2:np.array([100.])})
        self.assertEqual(r['reason'],'tp2');self.assertAlmostEqual(r['gross'],6.5)
    def test_short_path_and_ctc(self):
        p=dict(e=0,last=2,d=-1,entry=100.)
        r=execute(p,{0:np.array([100.,95.,100.]),1:np.array([100.]),2:np.array([100.])})
        self.assertEqual(r['reason'],'ctc');self.assertTrue(r['tp1'])
    def test_raw_ohlc(self):
        x=pd.DataFrame({'open':[100.],'high':[102.],'low':[99.],'close':[101.]})
        verify_ohlc(x,{0:np.array([100.,102.,99.,101.])})
        with self.assertRaises(ValueError):verify_ohlc(x,{0:np.array([100.,103.,99.,101.])})
    def test_ablation(self):
        p={'divergence':True,'absorption':False}
        self.assertTrue(allowed(p,'cvd'));self.assertFalse(allowed(p,'full_exhaustion'))
if __name__=='__main__':unittest.main()
