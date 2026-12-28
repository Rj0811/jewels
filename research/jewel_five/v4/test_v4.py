import unittest
import numpy as np
import pandas as pd
from run import model_features, labels, fit_model, score, filtered, calibration, FEATURE_NAMES
from v2.run import market_structure

class V4Tests(unittest.TestCase):
    def setUp(self):
        r=np.random.default_rng(17); n=160
        c=3800+r.normal(0,.7,n).cumsum()
        o=np.r_[c[0],c[:-1]]
        h=np.maximum(c,o)+1
        l=np.minimum(c,o)-1
        self.x=pd.DataFrame(dict(open=o,high=h,low=l,close=c,atr=2.,volume_ratio=1.2,
              ret5=pd.Series(c).diff(5).to_numpy(),ema20=c-.1,ema60=c-.2,flow=r.uniform(-.5,.5,n),
              depth=r.uniform(-.5,.5,n),oi_change=.001,basis=.2,premium=.001),
              index=pd.date_range("2026-11-02",periods=n,freq="min",tz="UTC"))
        self.x["hi60"]=self.x.high.shift().rolling(60).max()
        self.x["lo60"]=self.x.low.shift().rolling(60).min()
        self.sig=np.where(np.arange(n)%2,1,-1)

    def test_feature_prefix_and_names(self):
        m=model_features(self.x,self.sig)
        pd.testing.assert_frame_equal(m.iloc[:100],model_features(self.x.iloc[:100],self.sig[:100]))
        self.assertEqual(tuple(m.columns),FEATURE_NAMES)

    def test_label_windows_fit(self):
        y=labels(self.x,self.sig,"train_early",market_structure(self.x))
        self.assertGreater(len(y),0)
        self.assertLessEqual(y.index.max()+60,len(self.x)-1)
        self.assertTrue(set(y.outcome).issubset({"tp1","stop","timeout"}))

    def test_model_and_gate(self):
        m=model_features(self.x,self.sig)
        ids=np.arange(65,100)
        y=pd.DataFrame(dict(outcome=np.where(ids%2,"tp1","stop"),gross=np.where(ids%2,5.,-5.)),index=ids)
        model,pay=fit_model(m,y)
        pred=score(model,pay,m,self.x,ids)
        self.assertTrue(pred.p_target.between(0,1).all())
        self.assertTrue(np.isfinite(pred.expected_net).all())
        self.assertTrue((filtered(self.sig,pred,0)[ids]==np.where(pred.expected_net>=0,self.sig[ids],0)).all())
        self.assertTrue((filtered(self.sig,pred,100)==0).all())
        result=calibration(y,pred,.5)
        self.assertTrue(0<=result["brier"]<=1)

if __name__=="__main__": unittest.main()
