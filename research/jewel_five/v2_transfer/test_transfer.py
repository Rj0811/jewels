import unittest
from unittest.mock import patch
import numpy as np
import pandas as pd
from run import raw_trade,fill_limit,fvg_candidates,replay_fvg
class Tests(unittest.TestCase):
    def setUp(self):
        t=pd.date_range('2026-11-02 07:00',periods=80,freq='min',tz='UTC')
        self.x=pd.DataFrame(dict(open=104.,high=105.,low=102.,close=104.),index=t)
        self.cf=pd.DataFrame(dict(anchor=100.),index=t)
    def test_full(self):
        q=raw_trade(self.x,{1:np.array([100.,105.])},1,1,1,100.)
        self.assertEqual(q['exit'],105.)
    def test_partial(self):
        q=raw_trade(self.x,{1:np.array([100.,105.,110.])},1,1,1,100.,partial=True)
        self.assertAlmostEqual(q['exit'],106.5);self.assertTrue(q['tp2'])
    def test_ctc_short(self):
        q=raw_trade(self.x,{1:np.array([100.,95.,99.97641])},1,1,-1,100.,partial=True)
        self.assertTrue(q['tp1']);self.assertEqual(q['reason'],'ctc')
    def test_trade_through(self):
        p=(0,1,103.,100.,2)
        self.assertEqual(fill_limit({1:np.array([103.]),2:np.array([102.99])},p),(2,0,2))
    def test_fvg_anchor_gate(self):
        with patch('run.fvg_at',return_value=106.):
            z=fvg_candidates(self.x,[(2,61,1,104.,99.)],self.cf,'2026-11-03')
        self.assertIsNone(z[0][1])
        with patch('run.fvg_at',return_value=103.):
            z=fvg_candidates(self.x,[(2,61,1,104.,99.)],self.cf,'2026-11-03')
        self.assertEqual(z[0][1],(1,1,103.,100.,6))
    def test_anchor_invalid_before_confirmation(self):
        self.x.iloc[2,self.x.columns.get_loc('low')]=99.
        with patch('run.fvg_at',return_value=None):
            z=fvg_candidates(self.x,[(2,61,1,104.,99.)],self.cf,'2026-11-03')
        self.assertEqual(z[0][2],'anchor_invalidated')
if __name__=='__main__':unittest.main()
