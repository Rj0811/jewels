import unittest
import numpy as np
import pandas as pd
from run import candidate_plans,baseline,stats
from retest_entry.run import run_schedule

class TestAudit(unittest.TestCase):
    def setUp(self):
        t=pd.date_range('2026-10-05',periods=80,freq='min',tz='UTC')
        self.x=pd.DataFrame(dict(open=103.,high=104.,low=102.,close=103.,atr=1.),index=t)
        self.sig=np.zeros(len(t),int);self.sig[1]=1
        self.cf=pd.DataFrame({'anchor':100.},index=t)
    def test_direct_no_wait(self):
        b,g=candidate_plans(self.x,self.sig,self.cf,'2026-10-01','2026-11-01')
        self.assertEqual(b[0],g[0][1]);self.assertEqual(g[0][2],'direct')
    def test_reject_chase(self):
        self.x.loc[self.x.index[2],'open']=106.
        _,g=candidate_plans(self.x,self.sig,self.cf,'2026-10-01','2026-11-01')
        self.assertIsNone(g[0][1])
    def test_fee_raw(self):
        b,g=candidate_plans(self.x,self.sig,self.cf,'2026-10-01','2026-11-01')
        tape={2:np.array([103.,108.])}
        t=baseline(self.x,b,tape);q,_=run_schedule(self.x,g,self.cf,tape)
        self.assertEqual(t.exit.iloc[0],q.exit.iloc[0]);self.assertAlmostEqual(stats(t)['costs']['1.18']['net_points'],4.975,places=3)
    def test_boundary(self):
        b,g=candidate_plans(self.x,self.sig,self.cf,'2026-10-01','2026-10-05')
        self.assertEqual((b,g),([],[]))
if __name__=='__main__':unittest.main()
