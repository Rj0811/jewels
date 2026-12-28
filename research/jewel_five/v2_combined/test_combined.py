import unittest
import numpy as np
import pandas as pd
from run import session_gate,replay_partial
class CombinedTests(unittest.TestCase):
    def setUp(self):
        self.x=pd.DataFrame(index=pd.date_range('2026-11-02 06:59',periods=650,freq='min',tz='UTC'))
    def candidate(self,i,d=1):
        e=i+1;return (i,(e,e+59,d,100.,100.-d*5),'direct',e)
    def test_entry_window_boundaries(self):
        values=[0,209,210,359,360,599,600]
        got=session_gate(self.x,[self.candidate(i) for i in values])
        self.assertEqual([x[0] for x in got],[0,209,360,599])
    def test_partial_session(self):
        gs=session_gate(self.x,[self.candidate(0)])
        t,counts=replay_partial(self.x,{1:np.array([100.,105.,110.])},gs)
        self.assertEqual(counts['filled'],1)
        self.assertAlmostEqual(t.exit.iloc[0],106.5)
    def test_short(self):
        gs=session_gate(self.x,[self.candidate(0,-1)])
        t,_=replay_partial(self.x,{1:np.array([100.,95.,90.])},gs)
        self.assertAlmostEqual(t.exit.iloc[0],93.5)
    def test_fee_ctc(self):
        gs=session_gate(self.x,[self.candidate(0)])
        t,_=replay_partial(self.x,{1:np.array([100.,105.,100.0236])},gs)
        self.assertEqual(t.reason.iloc[0],'ctc')
    def test_no_overlap(self):
        gs=session_gate(self.x,[self.candidate(0),self.candidate(1)])
        tape={1:np.array([100.,105.]),2:np.array([106.,110.])}
        t,counts=replay_partial(self.x,tape,gs)
        self.assertEqual(len(t),1);self.assertEqual(counts['blocked'],1)
if __name__=='__main__':unittest.main()
