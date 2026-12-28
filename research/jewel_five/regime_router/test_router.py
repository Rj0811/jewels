import unittest
import numpy as np
import pandas as pd
from run import classify_regime,route_signals,execute,plans,Config
from v2.run import market_structure

class RouterTests(unittest.TestCase):
    def setUp(self):
        rng=np.random.default_rng(11);n=1000
        c=3800+rng.normal(0,.8,n).cumsum();o=np.r_[c[0],c[:-1]]
        self.x=pd.DataFrame(dict(open=o,high=np.maximum(o,c)+.5,low=np.minimum(o,c)-.5,close=c,
            atr=1.5,flow=rng.uniform(-.5,.5,n)),index=pd.date_range('2026-11-02',periods=n,freq='min',tz='UTC'))
        self.x['hi60']=self.x.high.shift().rolling(60).max()
        self.x['lo60']=self.x.low.shift().rolling(60).min()

    def test_prefix_state_and_routes(self):
        s,r,_=route_signals(self.x);a,b,_=route_signals(self.x.iloc[:800])
        pd.testing.assert_frame_equal(r.iloc[:800],b)
        for key in s:np.testing.assert_array_equal(s[key][:800],a[key])
        self.assertTrue((r.route.iloc[:60]=='unknown').all())
        self.assertTrue(((s['flow']==0)|(s['flow']==s['simple'])).all())

    def test_partial_ctc_and_second_target(self):
        x=self.x.iloc[:3].copy();x.iloc[0,x.columns.get_loc('open')]=100
        reg=pd.DataFrame({'route':['range']*3},index=x.index)
        st=pd.DataFrame({'pivot_lo':[95,95,95],'pivot_hi':[105,105,105]},index=x.index)
        p=(0,2,1,100.,95.)
        q=execute(x,p,reg,st,Config('simple','fixed_half'),{0:np.array([100.,105.,110.])})
        self.assertEqual(q['exit'],107.5)
        self.assertTrue(q['tp2'])

    def test_structural_cost_and_weekday_gate(self):
        x=self.x.copy();x['open']=4000.
        st=pd.DataFrame({'pivot_lo':np.full(len(x),3998.4),'pivot_hi':np.full(len(x),4002.)},index=x.index)
        sig=np.zeros(len(x),int);sig[100]=1
        p=list(plans(x,sig,'discovery',Config('simple','structural_1r'),st))
        self.assertEqual(len(p),1) # risk 1.75 > CTC ~1.60
        st['pivot_lo']=3998.55 # risk 1.60, just below true fee-adjusted CTC
        self.assertEqual(list(plans(x,sig,'discovery',Config('simple','structural_1r'),st)),[])
        x.index=pd.date_range('2026-11-07',periods=len(x),freq='min',tz='UTC')
        self.assertEqual(list(plans(x,sig,'discovery',Config('simple','fixed_full5'),st)),[])

if __name__=='__main__':unittest.main()
