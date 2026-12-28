import unittest
import numpy as np
import pandas as pd
from run import outcome_grid, eligible_indices, stat

class TestMissed(unittest.TestCase):
    def setUp(self):
        self.x=pd.DataFrame(dict(open=100.,high=101.,low=99.,close=100.),
          index=pd.date_range('2026-11-02',periods=120,freq='min',tz='UTC'))
    def test_tie_is_stop_first(self):
        self.x.iloc[1]=[100,106,94,100]
        t=outcome_grid(self.x,np.array([0]))
        self.assertTrue((t.outcome=='stop').all())
        self.assertTrue(t.ambiguous.all())
    def test_next_open_and_independent_side(self):
        self.x.iloc[0]=[100,120,80,100]
        self.x.iloc[1]=[100,105,99,104]
        t=outcome_grid(self.x,np.array([0]))
        self.assertEqual(t[t.side==1].iloc[0].outcome,'target')
        self.assertEqual(t[t.side==-1].iloc[0].outcome,'stop')
        self.assertEqual(stat(t)['targets'],1)
    def test_weekends_and_boundaries(self):
        self.assertEqual(len(eligible_indices(self.x)),60)
        self.x.index=pd.date_range('2026-11-07',periods=120,freq='min',tz='UTC')
        self.assertEqual(len(eligible_indices(self.x)),0)
if __name__=='__main__':unittest.main()
