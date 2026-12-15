import unittest
import pandas as pd

from ict_smc_system.pro_trader_brain import ProTraderBrain


def _make_df(rows):
    times = pd.date_range("2026-12-04 08:00", periods=len(rows), freq="5min", tz="UTC")
    return pd.DataFrame(rows, index=times, columns=["open", "high", "low", "close", "volume"])


class TestProTraderBrain(unittest.TestCase):
    def test_midnight_fibs_detects_po3_discount_and_ote(self):
        rows = [
            (100.0, 101.0, 99.0, 100.0, 100),
            (100.0, 110.0, 100.0, 109.0, 100),
            (109.0, 109.5, 103.0, 103.5, 100),
            (103.5, 104.0, 101.5, 102.0, 100),
            (102.0, 103.0, 101.8, 102.8, 100),
        ]
        df = _make_df(rows)
        fibs = ProTraderBrain.compute_midnight_fibs(
            df,
            {"midnightOpen": 106.0, "asianHigh": 108.0, "asianLow": 102.0},
            current_price=102.8,
        )
        self.assertIsNotNone(fibs)
        self.assertEqual(fibs["po3Bias"], "DISCOUNT_BELOW_MIDNIGHT")
        self.assertTrue(fibs["inBullishOte"])

    def test_fresh_msnr_reaction_enriched_with_midnight_and_ote_confluences(self):
        rows = [
            (105.0, 106.0, 104.0, 104.5, 100),
            (104.5, 105.0, 102.0, 102.2, 100),
            (102.2, 102.5, 100.0, 100.5, 100),
            (100.5, 101.0, 99.6, 100.2, 100),
            (100.2, 101.8, 99.9, 101.5, 100),
        ]
        df = _make_df(rows)
        brain = ProTraderBrain()
        res = brain.evaluate(
            current_tf="5m",
            current_df=df,
            current_res={"structure": {"trend": "bullish", "events": [{"type": "CHoCH", "direction": "bullish", "index": 4}]}},
            curr_atr=1.2,
            all_obs=[],
            all_fvgs=[],
            all_liquidity=[{"type": "buy_side", "price": 105.5, "swept": False}],
            all_msnr=[{"type": "V_SUPPORT", "status": "FRESH", "direction": "bullish", "price": 100.1, "wickPrice": 99.6, "tf": "15m", "broken": False}],
            narrative={"midnightOpen": 104.0, "asianHigh": 105.5, "asianLow": 100.2},
            kz_dict={"currentSession": "London Open"},
        )
        self.assertIsNotNone(res["bestPlan"])
        self.assertEqual(res["bestPlan"]["playbook"], "MSNR_QML_REACTION")
        self.assertEqual(res["bestPlan"]["setupType"], "LONG")
        self.assertIn("OTE Fib 61.8-78.6%", res["bestPlan"]["confluences"])
        self.assertIn("PO3 Midnight Alignment", res["bestPlan"]["confluences"])

    def test_ignores_5m_msnr_and_naked_15m_ob_without_fresh_htf_msnr(self):
        rows = [
            (105.0, 106.0, 104.0, 104.5, 100),
            (104.5, 105.0, 102.0, 102.2, 100),
            (102.2, 102.5, 100.0, 100.5, 100),
            (100.5, 101.0, 99.6, 100.2, 100),
            (100.2, 101.8, 99.9, 101.5, 100),
        ]
        df = _make_df(rows)
        brain = ProTraderBrain()
        res = brain.evaluate(
            current_tf="5m",
            current_df=df,
            current_res={"structure": {"trend": "bearish", "events": []}},
            curr_atr=1.2,
            all_obs=[{"type": "bullish", "tf": "15m", "low": 99.5, "high": 100.5, "broken": False, "mitigated": False}],
            all_fvgs=[],
            all_liquidity=[{"type": "buy_side", "price": 105.5, "swept": False}],
            all_msnr=[{"type": "V_SUPPORT", "status": "FRESH", "direction": "bullish", "price": 100.1, "wickPrice": 99.6, "tf": "5m", "broken": False}],
            narrative=None,
            kz_dict={"currentSession": "London Open"},
        )
        self.assertIsNone(res["bestPlan"])


if __name__ == "__main__":
    unittest.main()
