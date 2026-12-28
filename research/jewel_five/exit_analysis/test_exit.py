import unittest
import numpy as np
import pandas as pd
from run import ctc_price,exact_trade

class ExitTests(unittest.TestCase):
    def setUp(self):
        self.x=pd.DataFrame(index=pd.date_range("2026-11-02",periods=3,freq="min",tz="UTC"))
        self.plan=(0,2,1,100.,95.)

    def test_ctc_formula_both_sides(self):
        for side in (-1,1):
            p=ctc_price(4000,side,2)
            self.assertAlmostEqual(side*(p-4000)-.0002*(p+4000),0,places=9)

    def test_half_then_ctc_same_minute(self):
        t=exact_trade(self.x,self.plan,"half_ctc_2r",{0:np.array([100.,105.,104.,100.04])})
        self.assertTrue(t["tp1"])
        self.assertEqual(t["reason"],"runner_stop")
        self.assertAlmostEqual(t["exit"],102.52)

    def test_half_then_two_r(self):
        t=exact_trade(self.x,self.plan,"half_ctc_2r",{0:np.array([100.,105.,110.])})
        self.assertTrue(t["tp2"])
        self.assertEqual(t["exit"],107.5)

    def test_mfe_stops_at_exit(self):
        t=exact_trade(self.x,self.plan,"full_1r",{0:np.array([100.,102.,95.,110.])})
        self.assertEqual(t["mfe"],2.)
        self.assertEqual(t["mae"],5.)
        self.assertFalse(t["tp1"])

    def test_uncapped_runner(self):
        t=exact_trade(self.x,self.plan,"half_ctc_trail_uncapped",{0:np.array([100.,105.,112.]),1:np.array([112.,109.]),2:np.array([108.])})
        self.assertEqual(t["reason"],"runner_stop")
        self.assertEqual(t["exit"],107.)
        self.assertEqual(t["runner_peak"],12.)

if __name__=="__main__": unittest.main()
