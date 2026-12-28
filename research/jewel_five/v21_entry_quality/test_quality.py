import unittest
import numpy as np
import pandas as pd
from run import eligible,gate_schedule

class QualityTests(unittest.TestCase):
    def test_flow_threshold(self):
        self.assertTrue(eligible(.16,3,'flow_le58'))
        self.assertFalse(eligible(.16001,1,'flow_le58'))
        self.assertTrue(eligible(-.5,3,'flow_le58'))
    def test_body_threshold(self):
        self.assertTrue(eligible(.9,2.,'body_le2atr'))
        self.assertFalse(eligible(0,2.001,'body_le2atr'))
    def test_both_and_missing(self):
        self.assertTrue(eligible(.1,1.5,'both'))
        self.assertFalse(eligible(.17,1.5,'both'))
        self.assertFalse(eligible(.1,2.1,'both'))
        self.assertFalse(eligible(np.nan,1.,'both'))
        self.assertTrue(eligible(np.nan,np.nan,'control'))
    def test_filter_before_scheduler(self):
        cf=pd.DataFrame({'flow':[.2,.1,.1],'body_atr':[1,3,1]})
        gate=[(0,None,'expired',1),(1,(2,61,1,4000,3995),'direct',2),(2,None,'expired',3)]
        self.assertEqual(gate_schedule(gate,cf,'both'),[gate[2]])
        self.assertEqual(gate_schedule(gate,cf,'flow_le58'),gate[1:])

if __name__=='__main__':unittest.main()
