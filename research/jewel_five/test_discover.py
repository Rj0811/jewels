import unittest
import numpy as np
import pandas as pd
from discover import simulate, stats, known_asof

class TestReplay(unittest.TestCase):
    def setUp(self):
        self.x=pd.DataFrame(dict(open=100.,high=101.,low=99.,close=100.),
                            index=pd.date_range("2026-11-02",periods=100,freq="min",tz="UTC"))
        self.signal=np.zeros(100)
        self.signal[1:4]=1

    def test_next_open_and_stop_first(self):
        self.x.iloc[1,self.x.columns.get_loc("high")]=200
        self.x.iloc[2]=[100,106,94,100]
        t=simulate(self.x,self.signal,"discovery",30)
        self.assertEqual(t.iloc[0].entry_time,self.x.index[2].isoformat())
        self.assertEqual(t.iloc[0].reason,"stop")
        self.assertTrue(t.iloc[0].ambiguous)
        self.assertEqual(t.iloc[0].exit,95)
        self.assertEqual(t.iloc[1].entry_time,self.x.index[3].isoformat())

    def test_costs_and_nonoverlap(self):
        self.x.iloc[5]=[100,106,99,105]
        t=simulate(self.x,self.signal,"discovery",30)
        self.assertEqual(len(t),1)
        self.assertEqual(stats(t,0)["net_points"],5)
        self.assertAlmostEqual(stats(t,2)["net_points"],4.959)

    def test_known_asof_no_future(self):
        s=pd.Series([1,2],index=self.x.index[[0,2]])
        output=known_asof(s,self.x.index,"1min","5min")
        self.assertTrue(np.isnan(output.iloc[0]))
        self.assertEqual(output.iloc[2],1)
        self.assertEqual(output.iloc[3],2)

    def test_weekend(self):
        self.x.index=pd.date_range("2026-11-07",periods=100,freq="min",tz="UTC")
        self.assertTrue(simulate(self.x,self.signal,"discovery",30).empty)

if __name__=="__main__": unittest.main()
