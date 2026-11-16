import unittest
from scripts.run_xauusd_sweep_scalp_selective_backtest import ema, bias_at, metrics

class SweepScalpTests(unittest.TestCase):
    def test_ema(self):
        self.assertAlmostEqual(ema([1,2,3],2),2.5555555556)
    def test_bias_neutral_on_short_history(self):
        self.assertEqual(bias_at([], 9999999999), "neutral")
    def test_empty_metrics(self):
        self.assertEqual(metrics([],10)["trades"],0)

if __name__ == "__main__": unittest.main()
