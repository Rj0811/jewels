import unittest
from unittest.mock import patch
import pandas as pd
import numpy as np
from run import classify,regime_context

class ReviewTests(unittest.TestCase):
    @patch('run.raw_trade')
    def test_classifier_respects_busy_and_rejected(self,mock):
        mock.side_effect=lambda x,tape,e,last,d,entry,partial: dict(entry_index=e,exit_index=e+2)
        cf=pd.DataFrame({'flow':[.2,.1,.1,.2,.1,.1],'body_atr':[1]*6})
        gate=[(i,(i+1,i+60,1,100,95),'direct',i+1) for i in range(6)]
        tape={i:np.array([100.]) for i in range(1,7)}
        q,c=classify(None,tape,gate,cf)
        self.assertEqual(q.disposition.tolist(),['flow_rejected_free','taken','blocked_allowed','flow_rejected_busy','taken','blocked_allowed'])
        self.assertEqual(c['taken'],2)
    @patch('run.raw_trade')
    def test_invalid_allowed_plan_reserves_scheduler(self,mock):
        mock.side_effect=lambda x,tape,e,last,d,entry,partial: dict(entry_index=e,exit_index=e)
        cf=pd.DataFrame({'flow':[.1,.1,.1],'body_atr':[1]*3})
        gate=[(0,None,'expired',2),(1,(2,61,1,100,95),'direct',2),(2,(3,62,1,100,95),'direct',3)]
        q,c=classify(None,{2:np.array([100.]),3:np.array([100.])},gate,cf)
        self.assertEqual(q.disposition.tolist(),['blocked_allowed','taken'])
    def test_regime_uses_prior_bars(self):
        x=pd.DataFrame({'close':np.arange(1500,dtype=float),'atr':np.ones(1500)})
        t=pd.DataFrame({'entry_index':[1499]})
        first=regime_context(x,t)
        x.loc[1498:,'close']=1e9;x.loc[1498:,'atr']=1e9
        second=regime_context(x,t)
        self.assertEqual(first.efficiency60.iloc[0],second.efficiency60.iloc[0])
        self.assertEqual(first.relative_atr.iloc[0],second.relative_atr.iloc[0])

if __name__=='__main__':unittest.main()
