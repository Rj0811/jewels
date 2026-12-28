import unittest
import numpy as np
import pandas as pd
from run import replay_one, replay, metrics, Config
from v2.run import market_structure

class V3Tests(unittest.TestCase):
    def setUp(self):
        self.x=pd.DataFrame(dict(open=100.,high=101.,low=99.,close=100.,atr=1.),
                            index=pd.date_range("2026-11-02 08:00",periods=125,freq="min",tz="UTC"))
        self.cfg=Config("fixed5","partial_trail","all")

    def test_partial_then_trailing_stop(self):
        self.x.iloc[1]=[100,106,99,105,1]
        self.x.iloc[2]=[105,108,104,107,1]
        self.x.iloc[3]=[107,107,104,105,1]
        t=replay_one(self.x,(1,60,1,100.,95.),self.cfg)
        # Half at 105; peak 108 leads to 105 trailing stop on following bar.
        self.assertEqual(t["exit"],105.)
        self.assertTrue(t["tp1"])
        self.assertFalse(t["tp2"])
        self.assertEqual(t["exit_index"],3)

    def test_tick_sequence_differs_from_conservative_bar(self):
        self.x.iloc[1]=[100,106,94,100,1]
        p=(1,60,1,100.,95.)
        minute=replay_one(self.x,p,self.cfg)
        tick=replay_one(self.x,p,self.cfg,{1:np.array([100.,105.,106.,95.,94.,100.])})
        self.assertEqual(minute["exit"],95.)
        self.assertTrue(minute["ambiguous"])
        self.assertEqual(tick["exit"],100.)
        self.assertTrue(tick["tp1"])

    def test_partial_and_second_target(self):
        self.x.iloc[1]=[100,111,99,110,1]
        t=replay_one(self.x,(1,60,1,100.,95.),self.cfg)
        self.assertEqual(t["exit"],107.5)
        self.assertTrue(t["tp2"])
        gross=metrics(pd.DataFrame([t]),0)
        net=metrics(pd.DataFrame([t]),2)
        self.assertEqual(gross["net_points"],7.5)
        self.assertAlmostEqual(net["net_points"],7.458,places=3)

    def test_short_mirror(self):
        self.x.iloc[1]=[100,101,94,95,1]
        self.x.iloc[2]=[95,96,92,93,1]
        self.x.iloc[3]=[93,96,93,95,1]
        t=replay_one(self.x,(1,60,-1,100.,105.),self.cfg)
        self.assertEqual(t["exit"],95.)

    def test_session_filter_and_overlap(self):
        signal=np.ones(len(self.x))
        structure=market_structure(self.x)
        t=replay(self.x,signal,"discovery",Config("fixed5","full5","europe"),structure)
        self.assertGreater(len(t),0)
        self.assertTrue((t.entry_index.iloc[1:].to_numpy()>t.exit_index.iloc[:-1].to_numpy()).all())
        self.assertTrue(replay(self.x,signal,"discovery",Config("fixed5","full5","asia"),structure).empty)

if __name__=="__main__": unittest.main()
