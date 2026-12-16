import unittest
import pandas as pd
from conservative_execution import execute

def frame(rows):
    return pd.DataFrame(rows,columns=["open","high","low","close","signal","stop_loss","take_profit"],index=pd.date_range("2026-01-01",periods=len(rows),freq="5min",tz="UTC"))

class ExecutionTests(unittest.TestCase):
    def test_next_open_and_stop_first(self):
        t=execute(frame([(100,130,80,100,"BUY",90,130),(101,140,89,110,"HOLD",0,0)]),0)
        self.assertEqual(len(t),1)
        self.assertEqual(t.iloc[0].entry,101)
        self.assertAlmostEqual(t.iloc[0].r_multiple,-1)
    def test_gap_stop(self):
        t=execute(frame([(100,101,99,100,"BUY",90,130),(100,105,95,100,"HOLD",0,0),(85,89,80,85,"HOLD",0,0)]),0)
        self.assertAlmostEqual(t.iloc[0].r_multiple,-1.5)
    def test_partial_then_be(self):
        t=execute(frame([(100,101,99,100,"BUY",90,130),(100,121,99,110,"HOLD",0,0)]),0)
        self.assertAlmostEqual(t.iloc[0].r_multiple,1)
    def test_short_stop_first(self):
        t=execute(frame([(100,101,99,100,"SELL",110,70),(100,111,69,90,"HOLD",0,0)]),0)
        self.assertAlmostEqual(t.iloc[0].r_multiple,-1)
    def test_cost_reduces_return(self):
        f=frame([(100,101,99,100,"BUY",90,130),(100,131,99,130,"HOLD",0,0)])
        self.assertLess(execute(f,5).iloc[0].r_multiple,execute(f,0).iloc[0].r_multiple)

    def test_one_r_partial_be(self):
        f=frame([(100,101,99,100,"BUY",90,130),(100,111,99,108,"HOLD",0,0)])
        self.assertAlmostEqual(execute(f,0,"one_r_be").iloc[0].r_multiple,.5)
    def test_one_r_target(self):
        f=frame([(100,101,99,100,"BUY",90,130),(100,105,99,104,"HOLD",0,0),(104,111,103,110,"HOLD",0,0),(110,121,109,120,"HOLD",0,0)])
        self.assertAlmostEqual(execute(f,0,"one_r_be").iloc[0].r_multiple,1.5)
    def test_trail_next_bar(self):
        f=frame([(100,101,99,100,"BUY",90,130),(100,105,99,104,"HOLD",0,0),(104,111,103,110,"HOLD",0,0),(110,116,102,110,"HOLD",0,0),(110,112,104,105,"HOLD",0,0)])
        t=execute(f,0,"one_r_trail").iloc[0]
        self.assertAlmostEqual(t.r_multiple,.75)
        self.assertEqual(t.exit_time,f.index[-1])
    def test_short_trail(self):
        f=frame([(100,101,99,100,"SELL",110,70),(100,101,95,96,"HOLD",0,0),(96,97,89,90,"HOLD",0,0),(90,98,84,90,"HOLD",0,0),(90,96,88,95,"HOLD",0,0)])
        self.assertAlmostEqual(execute(f,0,"one_r_trail").iloc[0].r_multiple,.75)
    def test_ambiguous_stop_first(self):
        f=frame([(100,101,99,100,"BUY",90,130),(100,121,89,110,"HOLD",0,0)])
        self.assertAlmostEqual(execute(f,0,"one_r_trail").iloc[0].r_multiple,-1)

if __name__=="__main__":
    unittest.main()
