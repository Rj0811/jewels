import unittest
from unittest.mock import patch
import numpy as np
import pandas as pd
from run import setups,trade_events,known_levels

class ReplayTests(unittest.TestCase):
    def sample(self):
        i=pd.date_range('2026-11-02 07:00',periods=80,freq='min',tz='UTC')
        x=pd.DataFrame({'open':100.4,'high':100.9,'low':100.2,'close':100.6,'atr':1.,'flow':.04},index=i)
        x.iloc[5]=[100.4,100.8,99.5,100.4,1.,.04]
        x.iloc[6]=[100.4,102.4,100.2,102.2,1.,.04]
        x.iloc[7]=[101.1,102.1,100.9,101.8,1.,.04]
        x.iloc[8]=[101.8,102.2,101.5,102.,1.,.04]
        z=pd.DataFrame({k:np.nan for k in ('asia_hi','asia_lo','prev_hi','prev_lo','hour_hi','hour_lo','swing_hi','swing_lo')},index=i)
        z['prev_lo']=100;z['swing_hi']=101
        return x,z
    def test_confirmed_after_break(self):
        x,z=self.sample();p,ev=setups(x,z,'2026-11-02','2026-11-03')
        self.assertEqual(len(p),1)
        self.assertEqual((p[0]['sweep_i'],p[0]['break_i'],p[0]['signal'],p[0]['e']),(5,6,7,8))
        self.assertEqual([e['kind'] for e in ev[:3]],['sweep','structure','confirm'])
    def test_confirmation_flow_gate(self):
        x,z=self.sample();x.loc[x.index[7],'flow']=.6
        p,ev=setups(x,z,'2026-11-02','2026-11-03')
        self.assertTrue(any(e['kind']=='flow_reject' for e in ev));self.assertEqual(len(p),0)
        self.assertEqual(len(setups(x,z,'2026-11-02','2026-11-03',False)[0]),1)
    def test_no_future_entry_marks(self):
        x,z=self.sample();p,_=setups(x,z,'2026-11-02','2026-11-03')
        q=p[0];e=q['e'];entry=q['entry']
        tape={k:np.array([entry]) for k in range(e,e+60)}
        tape[e+1]=np.array([entry+5.1]);tape[e+2]=np.array([entry+10.1])
        r,v=trade_events(x,tape,q)
        self.assertTrue(r['tp2']);self.assertEqual([k['i'] for k in v],[e,e+1,e+2])
    def test_asia_hidden_before_close(self):
        idx=pd.date_range('2026-11-02',periods=500,freq='min',tz='UTC')
        x=pd.DataFrame({'open':100.,'high':101.,'low':99.,'close':100.},index=idx)
        z=known_levels(x)
        self.assertTrue(z.asia_hi.iloc[:420].isna().all());self.assertEqual(z.asia_hi.iloc[420],101.)
if __name__=='__main__':unittest.main()
