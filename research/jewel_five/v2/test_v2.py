import unittest
import numpy as np
import pandas as pd
from run import market_structure, gaps, make_signals

class CausalityTests(unittest.TestCase):
    def setUp(self):
        r=np.random.default_rng(123)
        n=1000
        c=3800+r.normal(0,.8,n).cumsum()
        o=np.r_[c[0],c[:-1]]
        h=np.maximum(o,c)+r.random(n)*.6
        l=np.minimum(o,c)-r.random(n)*.6
        self.x=pd.DataFrame(dict(open=o,high=h,low=l,close=c,atr=1.,flow=r.uniform(-1,1,n),
                                 depth=r.uniform(-1,1,n),volume_ratio=1.2),
                            index=pd.date_range("2026-11-02",periods=n,freq="min",tz="UTC"))
        self.x["hi60"]=self.x.high.shift().rolling(60).max()
        self.x["lo60"]=self.x.low.shift().rolling(60).min()

    def test_prefix_pivots(self):
        pd.testing.assert_frame_equal(market_structure(self.x).iloc[:800],market_structure(self.x.iloc[:800]))

    def test_prefix_gap_state(self):
        pd.testing.assert_frame_equal(gaps(self.x).iloc[:800],gaps(self.x.iloc[:800]))

    def test_signals_prefix(self):
        full=make_signals(self.x)
        prefix=make_signals(self.x.iloc[:800])
        for k in full:
            np.testing.assert_array_equal(full[k][:800],prefix[k])

    def test_fvg_no_same_candle_retest(self):
        x=pd.DataFrame(dict(open=[100,100,103,103,102],high=[101,104,105,104,104],
                            low=[99,100,102,101.5,101.5],close=[100,103,104,103.5,103],atr=[1]*5))
        g=gaps(x)
        self.assertFalse(g.fvg_l.iloc[2])
        # after gap [101,102], a bullish retest closes above 102
        self.assertTrue(g.fvg_l.iloc[3])

if __name__=="__main__": unittest.main()
