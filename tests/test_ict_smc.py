"""
Unit Tests for ICT / SMC Quantitative Trading System.
"""

import unittest
import pandas as pd
import numpy as np

from ict_smc_system.trade_logger import resolve_paper_symbol
from ict_smc_system.analyzer import _select_post_choch_fvg_retest, _has_recent_directional_choch
from server import is_allowed_delta_proxy_url

from ict_smc_system import (
    DataEngine,
    DailyNarrativeEngine,
    SMCPatternEngine,
    MSNREngine,
    MSNRType,
    MSNRStatus,
    Direction,
    SwingType,
    MTFICTStrategy,
    SMCBacktester,
    generate_synthetic_ict_data
)



class TestScalpingStrategyEngine(unittest.TestCase):

    def _inputs(self, direction="bullish"):
        import pandas as pd
        from ict_smc_system.scalping_engine import ScalpingStrategyEngine
        index = pd.date_range("2026-04-01", periods=6, freq="1min", tz="UTC")
        if direction == "bullish":
            rows = [
                {"open": 100, "high": 101, "low": 99, "close": 100},
                {"open": 100, "high": 102, "low": 99, "close": 101},
                {"open": 101, "high": 104, "low": 101, "close": 103},
                {"open": 102, "high": 103, "low": 100.5, "close": 101.5},
                {"open": 101, "high": 103, "low": 100, "close": 102},
                {"open": 103, "high": 106, "low": 102.5, "close": 105.5},
            ]
            zone = {"type": "bullish", "low": 101, "high": 102,
                    "time": int(index[2].timestamp()), "broken": False, "mitigated": False}
            swept = {"type": "sell_side", "price": 99, "time": int(index[4].timestamp()), "swept": True}
            target = {"type": "buy_side", "price": 116, "swept": False}
        else:
            rows = [
                {"open": 100, "high": 101, "low": 99, "close": 100},
                {"open": 100, "high": 101, "low": 98, "close": 99},
                {"open": 99, "high": 99, "low": 96, "close": 97},
                {"open": 98, "high": 99.5, "low": 97, "close": 99},
                {"open": 99, "high": 100, "low": 97, "close": 98},
                {"open": 97, "high": 97.5, "low": 94, "close": 94.5},
            ]
            zone = {"type": "bearish", "low": 98, "high": 99,
                    "time": int(index[2].timestamp()), "broken": False, "mitigated": False}
            swept = {"type": "buy_side", "price": 101, "time": int(index[4].timestamp()), "swept": True}
            target = {"type": "sell_side", "price": 84, "swept": False}
        frame = pd.DataFrame(rows, index=index)
        mss = {"type": "CHoCH", "direction": direction, "index": 1,
               "time": int(index[1].timestamp())}
        return {
            "context_5m": {"structure": {"trend": direction}},
            "setup_3m": {"structure": {"trend": direction}},
            "execution_1m_df": frame,
            "execution_1m": {
                "structure": {"events": [mss]},
                "fvg": [zone],
                "liquidityPools": [swept, target],
            },
            "current_price": float(frame.close.iloc[-1]),
            "curr_atr": 2.0,
        }

    def test_bullish_scalp_uses_5m_3m_alignment_and_1m_trigger(self):
        from ict_smc_system.scalping_engine import ScalpingStrategyEngine
        plan = ScalpingStrategyEngine().generate_signal(**self._inputs("bullish"))
        self.assertIsNotNone(plan)
        self.assertEqual(plan["setupType"], "LONG")
        self.assertEqual(plan["executionTimeframe"], "1m")
        self.assertEqual(plan["contextTimeframe"], "5m")
        self.assertEqual(plan["setupTimeframe"], "3m")
        self.assertGreaterEqual(float(plan["riskReward"].split()[0]), 2.0)

    def test_bearish_scalp_is_supported(self):
        from ict_smc_system.scalping_engine import ScalpingStrategyEngine
        plan = ScalpingStrategyEngine().generate_signal(**self._inputs("bearish"))
        self.assertIsNotNone(plan)
        self.assertEqual(plan["setupType"], "SHORT")

    def test_scalp_rejects_misaligned_context_and_missing_sweep(self):
        from ict_smc_system.scalping_engine import ScalpingStrategyEngine
        engine = ScalpingStrategyEngine()
        inputs = self._inputs("bullish")
        inputs["setup_3m"]["structure"]["trend"] = "bearish"
        self.assertIsNone(engine.generate_signal(**inputs))
        inputs = self._inputs("bullish")
        inputs["execution_1m"]["liquidityPools"] = inputs["execution_1m"]["liquidityPools"][1:]
        self.assertIsNone(engine.generate_signal(**inputs))

    def test_scalp_rejects_fvg_predating_mss_and_no_structural_target(self):
        from ict_smc_system.scalping_engine import ScalpingStrategyEngine
        engine = ScalpingStrategyEngine()
        inputs = self._inputs("bullish")
        inputs["execution_1m"]["fvg"][0]["time"] -= 120
        self.assertIsNone(engine.generate_signal(**inputs))
        inputs = self._inputs("bullish")
        inputs["execution_1m"]["liquidityPools"] = inputs["execution_1m"]["liquidityPools"][:1]
        self.assertIsNone(engine.generate_signal(**inputs))



class TestContinuationStrategyEngine(unittest.TestCase):

    def _inputs(self, direction="bullish"):
        import pandas as pd
        index = pd.date_range("2026-03-01", periods=5, freq="5min", tz="UTC")
        if direction == "bullish":
            rows = [
                {"open": 100, "high": 101, "low": 99, "close": 100},
                {"open": 100, "high": 103, "low": 100, "close": 102},
                {"open": 102, "high": 106, "low": 102, "close": 105},
                {"open": 103, "high": 104, "low": 101, "close": 102},
                {"open": 103, "high": 106, "low": 102.5, "close": 105.5},
            ]
            zone = {"type": "bullish", "low": 101, "high": 102,
                    "time": int(index[2].timestamp()), "tf": "15m"}
            pool = {"type": "buy_side", "price": 116, "swept": False}
        else:
            rows = [
                {"open": 100, "high": 101, "low": 99, "close": 100},
                {"open": 100, "high": 100, "low": 97, "close": 98},
                {"open": 98, "high": 98, "low": 94, "close": 95},
                {"open": 97, "high": 99, "low": 96, "close": 98},
                {"open": 97, "high": 97.5, "low": 94, "close": 94.5},
            ]
            zone = {"type": "bearish", "low": 98, "high": 99,
                    "time": int(index[2].timestamp()), "tf": "15m"}
            pool = {"type": "sell_side", "price": 84, "swept": False}
        frame = pd.DataFrame(rows, index=index)
        bos = {"type": "BOS", "direction": direction,
               "index": 1, "time": int(index[1].timestamp())}
        return {
            "current_tf": "5m", "current_price": float(frame.close.iloc[-1]),
            "current_df": frame,
            "current_res": {"structure": {"events": [bos]},
                            "liquidityPools": [pool]},
            "mtf_obs": [], "mtf_fvgs": [zone], "curr_atr": 0.1,
        }

    def test_bullish_continuation_uses_bos_without_choch(self):
        from ict_smc_system.continuation_engine import ContinuationStrategyEngine
        engine = ContinuationStrategyEngine()
        plan = engine.generate_signal(**self._inputs("bullish"))
        self.assertIsNotNone(plan)
        self.assertEqual(plan["setupType"], "LONG")
        self.assertEqual(plan["status"], "TRIGGERED_CONTINUATION")
        self.assertGreaterEqual(float(plan["riskReward"].split()[0]), 2.0)
        self.assertIn("BOS", plan["ltfTrigger"])
        self.assertNotIn("CHoCH", plan["rationale"])

    def test_bearish_continuation_uses_bos_without_choch(self):
        from ict_smc_system.continuation_engine import ContinuationStrategyEngine
        plan = ContinuationStrategyEngine().generate_signal(**self._inputs("bearish"))
        self.assertIsNotNone(plan)
        self.assertEqual(plan["setupType"], "SHORT")
        self.assertGreaterEqual(float(plan["riskReward"].split()[0]), 2.0)

    def test_continuation_rejects_choch_only_and_missing_target(self):
        from ict_smc_system.continuation_engine import ContinuationStrategyEngine
        engine = ContinuationStrategyEngine()
        inputs = self._inputs("bullish")
        inputs["current_res"]["structure"]["events"][0]["type"] = "CHoCH"
        self.assertIsNone(engine.generate_signal(**inputs))
        inputs = self._inputs("bullish")
        inputs["current_res"]["liquidityPools"] = []
        self.assertIsNone(engine.generate_signal(**inputs))

    def test_continuation_rejects_zone_created_before_bos(self):
        from ict_smc_system.continuation_engine import ContinuationStrategyEngine
        inputs = self._inputs("bullish")
        inputs["mtf_fvgs"][0]["time"] = inputs["current_res"]["structure"]["events"][0]["time"] - 60
        self.assertIsNone(ContinuationStrategyEngine().generate_signal(**inputs))



class TestIndependentReversalEngine(unittest.TestCase):

    def _frame(self, rows):
        import pandas as pd
        index = pd.date_range("2026-01-01", periods=len(rows), freq="5min", tz="UTC")
        return pd.DataFrame(rows, index=index)

    def test_reversal_fvg_retest_accepts_bullish_post_choch_rejection(self):
        from ict_smc_system.analyzer import _select_post_choch_fvg_retest

        frame = self._frame([
            {"open": 100, "high": 101, "low": 99, "close": 100},
            {"open": 100, "high": 103, "low": 100, "close": 102},
            {"open": 102, "high": 104, "low": 101, "close": 103},
            {"open": 102, "high": 103, "low": 100.5, "close": 102.8},
        ])
        fvg = {"type": "bullish", "low": 101.0, "high": 102.0,
               "midPrice": 101.5, "time": int(frame.index[1].timestamp())}
        choch = {"type": "CHoCH", "direction": "bullish",
                 "time": int(frame.index[0].timestamp())}
        selected = _select_post_choch_fvg_retest(frame, [fvg], choch, "bullish")
        self.assertEqual(selected, fvg)

    def test_reversal_fvg_retest_accepts_bearish_post_choch_rejection(self):
        from ict_smc_system.analyzer import _select_post_choch_fvg_retest

        frame = self._frame([
            {"open": 100, "high": 101, "low": 99, "close": 100},
            {"open": 100, "high": 101, "low": 97, "close": 98},
            {"open": 98, "high": 100, "low": 96, "close": 97},
            {"open": 99, "high": 99.5, "low": 97, "close": 97.5},
        ])
        fvg = {"type": "bearish", "low": 98.0, "high": 99.0,
               "midPrice": 98.5, "time": int(frame.index[1].timestamp())}
        choch = {"type": "CHoCH", "direction": "bearish",
                 "time": int(frame.index[0].timestamp())}
        selected = _select_post_choch_fvg_retest(frame, [fvg], choch, "bearish")
        self.assertEqual(selected, fvg)

    def test_reversal_fvg_retest_rejects_fvg_created_before_choch(self):
        from ict_smc_system.analyzer import _select_post_choch_fvg_retest

        frame = self._frame([
            {"open": 100, "high": 102, "low": 99, "close": 101},
            {"open": 101, "high": 103, "low": 100, "close": 102},
            {"open": 102, "high": 104, "low": 101, "close": 103},
        ])
        fvg = {"type": "bullish", "low": 101.0, "high": 102.0,
               "midPrice": 101.5, "time": int(frame.index[0].timestamp())}
        choch = {"type": "CHoCH", "direction": "bullish",
                 "time": int(frame.index[1].timestamp())}
        self.assertIsNone(_select_post_choch_fvg_retest(frame, [fvg], choch, "bullish"))

    def test_reversal_engine_emits_typed_long_and_short_signals(self):
        from unittest.mock import patch
        from ict_smc_system.analyzer import ReversalStrategyEngine

        engine = ReversalStrategyEngine()
        for direction in ("LONG", "SHORT"):
            plan = {
                "setupType": direction, "status": "TRIGGERED",
                "entryPrice": 100.0, "stopLoss": 95.0 if direction == "LONG" else 105.0,
                "takeProfit": 110.0 if direction == "LONG" else 90.0,
                "riskReward": "2.00 R", "tf": "5m",
                "contextTimeframe": "4h", "setupTimeframe": "15m",
                "executionTimeframe": "5m", "triggerTime": 1767225600,
                "timestamp": 1767225900, "rationale": "Reversal regression",
            }
            with patch("ict_smc_system.analyzer.build_execution_plan", return_value=plan):
                signal = engine.analyze()
            self.assertEqual(signal.strategy, "reversal")
            self.assertEqual(signal.direction, direction)
            self.assertEqual(signal.risk_reward, 2.0)
            self.assertEqual(signal.execution_timeframe, "5m")


class TestStrategySignalContract(unittest.TestCase):

    def test_adapts_legacy_reversal_plan_without_losing_execution_fields(self):
        from ict_smc_system.strategy_signal import StrategySignal

        plan = {
            "setupType": "LONG",
            "status": "TRIGGERED (LTF MSS Confirmed)",
            "tf": "5m",
            "contextTimeframe": "4h",
            "setupTimeframe": "15m",
            "executionTimeframe": "5m",
            "entryPrice": 2650.0,
            "stopLoss": 2640.0,
            "takeProfit": 2690.0,
            "riskReward": "4.00 R",
            "triggerTime": 1700000000,
            "timestamp": 1700000300,
            "rationale": "Existing reversal rationale",
            "confluences": ["HTF POI", "CHoCH"],
            "htfZone": "4H Fresh Support",
        }
        signal = StrategySignal.from_execution_plan(plan, strategy="reversal")

        self.assertIsNotNone(signal)
        self.assertEqual(signal.strategy, "reversal")
        self.assertEqual(signal.direction, "LONG")
        self.assertEqual(signal.execution_timeframe, "5m")
        self.assertEqual(signal.setup_timeframe, "15m")
        self.assertEqual(signal.context_timeframe, "4h")
        self.assertEqual(signal.risk_reward, 4.0)
        self.assertEqual(signal.metadata["htfZone"], "4H Fresh Support")
        self.assertEqual(signal.to_dict()["entryPrice"], 2650.0)

    def test_empty_or_invalid_legacy_plan_does_not_create_signal(self):
        from ict_smc_system.strategy_signal import StrategySignal

        self.assertIsNone(StrategySignal.from_execution_plan(None))
        self.assertIsNone(StrategySignal.from_execution_plan({"status": "WAITING"}))

    def test_waiting_reversal_plan_keeps_status_without_fabricating_prices(self):
        from ict_smc_system.strategy_signal import StrategySignal

        signal = StrategySignal.from_execution_plan({
            "setupType": "SHORT",
            "status": "WAITING_LTF_CONFIRM",
            "tf": "5m",
            "timestamp": 1700000000,
        })
        self.assertEqual(signal.direction, "SHORT")
        self.assertEqual(signal.status, "WAITING_LTF_CONFIRM")
        self.assertIsNone(signal.entry_price)
        self.assertIsNone(signal.stop_loss)
        self.assertIsNone(signal.risk_reward)


class TestDeltaProxyAllowlist(unittest.TestCase):

    def test_allows_supported_delta_market_data_urls(self):
        self.assertTrue(is_allowed_delta_proxy_url("https://api.india.delta.exchange/v2/history/candles?symbol=MARK%3AXAUTUSD"))
        self.assertTrue(is_allowed_delta_proxy_url("https://api.delta.exchange/v2/tickers/XAUTUSD"))

    def test_rejects_non_https_and_untrusted_hosts(self):
        self.assertFalse(is_allowed_delta_proxy_url("http://api.india.delta.exchange/v2/tickers/XAUTUSD"))
        self.assertFalse(is_allowed_delta_proxy_url("https://api.india.delta.exchange.attacker.test/v2/tickers/XAUTUSD"))
        self.assertFalse(is_allowed_delta_proxy_url("https://attacker.test/v2/tickers/XAUTUSD"))

    def test_rejects_credentials_custom_ports_and_fragments(self):
        self.assertFalse(is_allowed_delta_proxy_url("https://user:pass@api.india.delta.exchange/v2/tickers/XAUTUSD"))
        self.assertFalse(is_allowed_delta_proxy_url("https://api.india.delta.exchange:8443/v2/tickers/XAUTUSD"))
        self.assertFalse(is_allowed_delta_proxy_url("https://api.india.delta.exchange/v2/tickers/XAUTUSD#fragment"))

    def test_rejects_unapproved_paths_and_invalid_ticker_segments(self):
        self.assertFalse(is_allowed_delta_proxy_url("https://api.india.delta.exchange/v2/orders"))
        self.assertFalse(is_allowed_delta_proxy_url("https://api.india.delta.exchange/v2/tickers/"))
        self.assertFalse(is_allowed_delta_proxy_url("https://api.india.delta.exchange/v2/tickers/XAUTUSD/extra"))
        self.assertFalse(is_allowed_delta_proxy_url("https://api.india.delta.exchange/v2/tickers/%2Fetc%2Fpasswd"))
        self.assertFalse(is_allowed_delta_proxy_url(None))


class TestMultiTimeframeExecutionConfirmation(unittest.TestCase):

    def test_accepts_recent_directional_15m_choch(self):
        events = [{"type": "CHoCH", "direction": "bullish", "index": 96}]
        self.assertTrue(_has_recent_directional_choch(events, "bullish", 100, max_age_bars=4))

    def test_rejects_stale_15m_choch(self):
        events = [{"type": "CHoCH", "direction": "bullish", "index": 95}]
        self.assertFalse(_has_recent_directional_choch(events, "bullish", 100, max_age_bars=4))

    def test_rejects_opposite_direction_15m_choch(self):
        events = [{"type": "CHoCH", "direction": "bearish", "index": 99}]
        self.assertFalse(_has_recent_directional_choch(events, "bullish", 100, max_age_bars=4))

    def test_bos_does_not_substitute_for_15m_choch(self):
        events = [{"type": "BOS", "direction": "bullish", "index": 99}]
        self.assertFalse(_has_recent_directional_choch(events, "bullish", 100, max_age_bars=4))


class TestPostChochFvgRetest(unittest.TestCase):

    def setUp(self):
        self.times = pd.date_range("2026-11-01", periods=5, freq="5min", tz="UTC")
        self.fvg = {"type": "bullish", "low": 100.0, "high": 102.0, "midPrice": 101.0,
                    "time": int(self.times[1].timestamp()), "broken": False, "mitigated": False}
        self.choch = {"type": "CHoCH", "direction": "bullish",
                      "time": int(self.times[0].timestamp()),
                      "startTime": int((self.times[0] - pd.Timedelta(minutes=10)).timestamp())}
        self.df = pd.DataFrame({
            "open": [99.0, 103.0, 102.5, 101.0, 101.2],
            "high": [100.0, 104.0, 103.0, 102.0, 103.0],
            "low": [98.0, 102.5, 100.5, 100.2, 100.8],
            "close": [99.5, 103.5, 101.0, 101.1, 102.2],
        }, index=self.times)

    def test_accepts_fvg_created_after_choch_retested_then_rejected(self):
        selected = _select_post_choch_fvg_retest(self.df, [self.fvg], self.choch, "bullish")
        self.assertEqual(selected, self.fvg)

    def test_rejects_fvg_that_predates_choch_even_if_start_time_is_earlier(self):
        old_fvg = {**self.fvg, "time": int((self.times[0] - pd.Timedelta(minutes=1)).timestamp())}
        self.assertIsNone(_select_post_choch_fvg_retest(self.df, [old_fvg], self.choch, "bullish"))

    def test_rejects_fvg_without_a_post_creation_retest(self):
        no_retest = self.df.copy()
        no_retest.loc[self.times[2]:, "low"] = 102.1
        no_retest.loc[self.times[2]:, "high"] = 104.0
        self.assertIsNone(_select_post_choch_fvg_retest(no_retest, [self.fvg], self.choch, "bullish"))

    def test_rejects_retest_without_directional_rejection_close(self):
        no_rejection = self.df.copy()
        no_rejection.loc[self.times[-1], ["open", "close"]] = [102.5, 101.2]
        self.assertIsNone(_select_post_choch_fvg_retest(no_rejection, [self.fvg], self.choch, "bullish"))

    def test_rejects_broken_or_mitigated_fvg(self):
        self.assertIsNone(_select_post_choch_fvg_retest(self.df, [{**self.fvg, "broken": True}], self.choch, "bullish"))
        self.assertIsNone(_select_post_choch_fvg_retest(self.df, [{**self.fvg, "mitigated": True}], self.choch, "bullish"))


class TestICTSMCSystem(unittest.TestCase):

    def test_paper_symbol_defaults_to_confirmed_xautusd(self):
        self.assertEqual(resolve_paper_symbol("XAUTUSD", configured_symbol=""), "XAUTUSD")

    def test_paper_symbol_rejects_mismatched_dashboard_selection(self):
        self.assertEqual(resolve_paper_symbol("PAXGUSD", configured_symbol="XAUTUSD"), "")

    def test_paper_symbol_environment_override_is_respected(self):
        self.assertEqual(resolve_paper_symbol("PAXGUSD", configured_symbol="PAXGUSD"), "PAXGUSD")

    def setUp(self):
        self.df_5m = generate_synthetic_ict_data(n_bars=600, start_price=2000.0, timeframe_minutes=5, seed=42)
        self.pattern_engine = SMCPatternEngine(swing_left_bars=2, swing_right_bars=2)

    def test_resampling_integrity(self):
        df_1h = DataEngine.resample_candles(self.df_5m, "1h")
        self.assertGreater(len(df_1h), 0)
        self.assertIn('bar_close_time', df_1h.columns)
        self.assertTrue((df_1h['bar_close_time'] > df_1h['bar_open_time']).all())

    def test_swing_is_not_confirmed_until_right_bars_close(self):
        dates = pd.date_range("2026-03-01", periods=7, freq="5min", tz="UTC")
        df = pd.DataFrame({
            "open": [8.0, 9.0, 9.5, 9.0, 9.2, 9.0, 10.5],
            "high": [9.0, 9.5, 10.0, 9.4, 9.6, 10.8, 11.0],
            "low": [7.5, 8.5, 9.0, 8.6, 8.8, 8.9, 10.0],
            "close": [8.5, 9.2, 9.4, 9.1, 9.3, 10.6, 10.8],
            "volume": [100] * 7,
        }, index=dates)
        engine = SMCPatternEngine(swing_left_bars=2, swing_right_bars=2, displacement_threshold=0.5)
        swings = engine.detect_swings(df)
        pivot = next(s for s in swings if s.type == SwingType.HIGH and s.index == 2)
        self.assertEqual(pivot.confirmed_index, 4)
        self.assertEqual(pivot.confirmed_time, dates[4])
        events = engine.detect_mss(df, swings)
        self.assertTrue(all(event.index > pivot.confirmed_index for event in events if event.broken_swing.index == 2))

    def test_fvg_detection_and_mitigation(self):
        # Create explicit 3-candle bullish FVG: low[2] > high[0]
        dates = pd.date_range("2026-01-01", periods=4, freq="1h", tz="UTC")
        df_fvg = pd.DataFrame({
            'open':  [100.0, 102.0, 108.0, 105.0],
            'high':  [101.0, 107.0, 110.0, 106.0],
            'low':   [99.0,  102.0, 104.0, 100.5],
            'close': [100.5, 106.5, 109.0, 101.0],
            'volume': [100, 500, 300, 400]
        }, index=dates)

        fvgs = self.pattern_engine.detect_fvgs(df_fvg)
        self.assertEqual(len(fvgs), 1)
        self.assertEqual(fvgs[0].direction, Direction.BULLISH)
        self.assertEqual(fvgs[0].top, 104.0)
        self.assertEqual(fvgs[0].bottom, 101.0)
        # Bar 3 low is 100.5, which mitigates the gap (100.5 <= 104.0)
        self.assertTrue(fvgs[0].mitigated)

    def test_dealing_range_equilibrium(self):
        swings = self.pattern_engine.detect_swings(self.df_5m)
        dr = self.pattern_engine.calculate_dealing_range(swings)
        self.assertIsNotNone(dr)
        self.assertGreater(dr.swing_high, dr.swing_low)
        self.assertAlmostEqual(dr.equilibrium, (dr.swing_high + dr.swing_low) / 2.0)
        self.assertEqual(dr.classify_zone(dr.swing_high), "PREMIUM")
        self.assertEqual(dr.classify_zone(dr.swing_low), "DISCOUNT")

    def test_strategy_and_backtester_pipeline(self):
        df_1h = DataEngine.resample_candles(self.df_5m, "1h")
        strategy = MTFICTStrategy(htf_timeframe="1h", ltf_timeframe="5m", pattern_engine=self.pattern_engine)
        signals = strategy.generate_signals(self.df_5m, df_1h)

        self.assertEqual(len(signals), len(self.df_5m))
        self.assertIn('signal', signals.columns)
        self.assertIn('htf_bias', signals.columns)

        # Verify scalp SL bounds (no massive 800+ point stops)
        actionable = signals[signals['signal'].isin(['BUY', 'SELL'])]
        if not actionable.empty:
            for _, row in actionable.iterrows():
                risk = abs(row['entry_price'] - row['stop_loss'])
                risk_pct = risk / row['entry_price']
                self.assertLess(risk_pct, 0.015, f"Risk {risk_pct:.4f} exceeds scalp maximum boundary")

        backtester = SMCBacktester()
        results = backtester.run_backtest(signals)
        self.assertIn('summary', results)
        self.assertIn('trades_df', results)

    def test_qml_detection(self):
        # Construct synthetic Quasimodo Over-Under pattern:
        # High (105) -> Low (98) -> Higher High (110) -> Lower Low (95) -> Retest (105)
        dates = pd.date_range("2026-01-01", periods=16, freq="15min", tz="UTC")
        prices = [
            (100, 102, 99, 101),
            (101, 105.5, 101, 105),  # H1 (Left Shoulder)
            (105, 105.2, 101, 101.5),
            (101.5, 102, 97.5, 98),  # L1
            (98, 104, 98, 103),
            (103, 110.5, 103, 110),  # H2 (Sweeps H1)
            (110, 110, 102, 102.5),
            (102.5, 103, 94.5, 95),  # L2 (Breaks L1)
            (95, 99, 95, 98),
            (98, 103, 97, 102),
            (102, 105.2, 101, 104.5),# Retest near H1
            (104.5, 105, 98, 98.5),
            (98.5, 99, 94, 94.5),
            (94.5, 95, 92, 92.5),
            (92.5, 93, 90, 90.5),
            (90.5, 91, 88, 88.5)
        ]
        df_qml = pd.DataFrame({
            'open': [p[0] for p in prices],
            'high': [p[1] for p in prices],
            'low': [p[2] for p in prices],
            'close': [p[3] for p in prices],
            'volume': [1000] * len(prices)
        }, index=dates)

        msnr_engine = MSNREngine(swing_window=1, rel_tolerance=0.005)
        levels = msnr_engine.detect_msnr_levels(df_qml, tf="15m")
        qml_levels = [l for l in levels if l.level_type == MSNRType.QML]
        self.assertGreater(len(qml_levels), 0)
        self.assertEqual(qml_levels[0].direction, "bearish")

    def test_daily_narrative_and_asian_sd(self):
        narrative = DailyNarrativeEngine.compute_narrative(self.df_5m)
        self.assertIsNotNone(narrative)
        self.assertGreater(narrative.pdh, 0.0)
        self.assertGreater(narrative.pdl, 0.0)
        self.assertGreaterEqual(narrative.pdh, narrative.pdl)
        self.assertTrue(any(tag in narrative.draw_on_liquidity for tag in ["BSL", "SSL", "NEUTRAL"]))

    def test_telegram_notifier_lifecycle(self):
        from ict_smc_system import TelegramNotifier
        notifier = TelegramNotifier()
        status = notifier.get_status()
        self.assertIn("configured", status)
        self.assertIn("enabled", status)

        sample_trade = {
            "id": "TRD-TEST1234",
            "symbol": "PAXGUSD",
            "timeframe": "5m",
            "direction": "LONG",
            "entryPrice": 2650.0,
            "stopLoss": 2640.0,
            "takeProfit": 2690.0,
            "riskReward": 4.0,
            "htfZone": "1H Fresh MSNR V-Support",
            "ltfTrigger": "5m CHoCH + FVG",
            "killZone": "London Open",
            "rationale": "Discount zone tap"
        }
        # Safe non-blocking execution in standby mode
        notifier.notify_trade_opened(sample_trade)
        notifier.notify_tp1_secured(sample_trade, 2670.0)
        notifier.notify_trade_closed({**sample_trade, "status": "TP_HIT", "pnlR": 3.0, "exitPrice": 2690.0})
        notifier.notify_trade_closed({**sample_trade, "status": "PARTIAL_TP1_BE", "pnlR": 1.0, "exitPrice": 2650.0})
        notifier.notify_trade_closed({**sample_trade, "status": "SL_HIT", "pnlR": -1.0, "exitPrice": 2640.0})


    def test_backtester_counts_drawdown_from_initial_equity(self):
        index = pd.date_range("2026-02-01", periods=2, freq="5min", tz="UTC")
        signals = pd.DataFrame({
            "open": [100.0, 100.0],
            "high": [101.0, 101.0],
            "low": [99.5, 98.0],
            "close": [100.0, 99.0],
            "signal": ["BUY", "HOLD"],
            "entry_price": [100.0, np.nan],
            "stop_loss": [99.0, np.nan],
            "take_profit": [106.0, np.nan],
            "risk_reward": [6.0, np.nan],
        }, index=index)
        result = SMCBacktester(enable_partial_tp=False).run_backtest(signals)
        self.assertEqual(result["summary"]["max_drawdown_r"], 1.0)

    def test_backtester_uses_adverse_order_when_tp1_and_stop_share_bar(self):
        index = pd.date_range("2026-02-02", periods=2, freq="5min", tz="UTC")
        signals = pd.DataFrame({
            "open": [100.0, 100.0],
            "high": [101.0, 103.0],
            "low": [99.5, 98.0],
            "close": [100.0, 100.0],
            "signal": ["BUY", "HOLD"],
            "entry_price": [100.0, np.nan],
            "stop_loss": [99.0, np.nan],
            "take_profit": [106.0, np.nan],
            "risk_reward": [6.0, np.nan],
        }, index=index)
        result = SMCBacktester(enable_partial_tp=True, tp1_r_target=2.0).run_backtest(signals)
        trade = result["trades_df"].iloc[0]
        self.assertFalse(bool(trade["tp1_hit"]))
        self.assertEqual(trade["exit_reason"], "STOP_LOSS")
        self.assertEqual(trade["r_multiple"], -1.0)


    def test_backtester_dataset_end_uses_initial_risk_after_tp1(self):
        index = pd.date_range("2026-02-03", periods=2, freq="5min", tz="UTC")
        signals = pd.DataFrame({
            "open": [100.0, 101.0],
            "high": [101.0, 103.5],
            "low": [99.5, 100.5],
            "close": [100.0, 101.0],
            "signal": ["BUY", "HOLD"],
            "entry_price": [100.0, np.nan],
            "stop_loss": [99.0, np.nan],
            "take_profit": [106.0, np.nan],
            "risk_reward": [6.0, np.nan],
        }, index=index)
        backtester = SMCBacktester(
            enable_partial_tp=True, tp1_ratio=0.5, tp1_r_target=2.0, slippage_pct=0.0
        )
        result = backtester.run_backtest(signals)
        trade = result["trades_df"].iloc[0]
        self.assertTrue(bool(trade["tp1_hit"]))
        self.assertEqual(trade["exit_reason"], "DATASET_END")
        # 50% booked at +2R; remaining 50% marked at +1R = +1.5R total.
        self.assertAlmostEqual(trade["r_multiple"], 1.5, places=4)


    def test_ltf_signals_are_prefix_invariant(self):
        # A historical signal must not change when later LTF/HTF candles arrive.
        prefix_len = 420
        full_htf = DataEngine.resample_candles(self.df_5m, "1h")
        prefix_strategy = MTFICTStrategy(
            htf_timeframe="1h", ltf_timeframe="5m", pattern_engine=self.pattern_engine
        )
        full_strategy = MTFICTStrategy(
            htf_timeframe="1h", ltf_timeframe="5m", pattern_engine=self.pattern_engine
        )
        prefix = prefix_strategy.generate_signals(
            self.df_5m.iloc[:prefix_len], full_htf
        )
        full = full_strategy.generate_signals(self.df_5m, full_htf)
        columns = ["signal", "ltf_mss", "htf_bias", "htf_zone", "htf_active_poi"]
        pd.testing.assert_frame_equal(
            prefix[columns], full.iloc[:prefix_len][columns],
            check_dtype=False
        )

    def test_trade_logger_normalizes_epoch_timestamp_units(self):
        from ict_smc_system.trade_logger import TradeLogger

        self.assertEqual(TradeLogger._to_sec(1_800_000_000), 1_800_000_000)
        self.assertEqual(TradeLogger._to_sec(1_800_000_000_000), 1_800_000_000)
        self.assertEqual(TradeLogger._to_sec(1_800_000_000_000_000), 1_800_000_000)

    def test_trade_logger_does_not_replay_entry_candle(self):
        import os
        import tempfile
        from ict_smc_system.trade_logger import TradeLogger

        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"))
            trades = [{
                "symbol": "XAUTUSD", "status": "OPEN", "direction": "LONG",
                "entryPrice": 100.0, "stopLoss": 90.0, "takeProfit": 130.0,
                "riskReward": 3.0, "openedAt": 1000, "tp1Hit": False
            }]
            changed = logger._update_open_trades(
                trades, "XAUTUSD",
                [{"time": 1000, "high": 125.0, "low": 95.0}],
                current_price=100.0
            )
            self.assertFalse(changed)
            self.assertEqual(trades[0]["status"], "OPEN")
            self.assertFalse(trades[0].get("tp1Hit", False))

    def test_trade_logger_prioritizes_stop_when_tp1_and_stop_share_candle(self):
        import os
        import tempfile
        from ict_smc_system.trade_logger import TradeLogger

        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"))
            trades = [{
                "symbol": "XAUTUSD", "status": "OPEN", "direction": "LONG",
                "entryPrice": 100.0, "stopLoss": 90.0, "takeProfit": 130.0,
                "riskReward": 3.0, "openedAt": 1000, "tp1Hit": False
            }]
            changed = logger._update_open_trades(
                trades, "XAUTUSD",
                [{"time": 1060, "high": 125.0, "low": 89.0}],
                current_price=100.0
            )
            self.assertTrue(changed)
            self.assertEqual(trades[0]["status"], "SL_HIT")
            self.assertEqual(trades[0]["pnlR"], -1.0)
            self.assertFalse(trades[0]["tp1Hit"])

    def test_trade_logger_records_gross_only_stop_loss_pnl(self):
        import os
        import tempfile
        from ict_smc_system.trade_logger import TradeLogger

        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"))
            trades = [{"symbol": "XAUTUSD", "status": "OPEN", "direction": "LONG",
                "entryPrice": 100.0, "stopLoss": 90.0, "takeProfit": 130.0,
                "riskReward": 3.0, "openedAt": 1000, "tp1Hit": False, "paperQuantity": 10.0}]
            logger._update_open_trades(trades, "XAUTUSD",
                [{"time": 1060, "high": 105.0, "low": 89.0}], current_price=95.0)
            trade = trades[0]
            self.assertEqual(trade["status"], "SL_HIT")
            self.assertAlmostEqual(trade["grossPnlR"], -1.0)
            self.assertAlmostEqual(trade["grossPnlUsd"], -100.0)
            self.assertNotIn("feesUsd", trade)
            self.assertNotIn("fundingPnlUsd", trade)

    def test_trade_logger_records_gross_tp1_partial_exit_pnl(self):
        import os
        import tempfile
        from ict_smc_system.trade_logger import TradeLogger

        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"), tp1_r_target=2.0, trail_trigger_r=0.0)
            trades = [{"symbol": "XAUTUSD", "status": "OPEN", "direction": "LONG",
                "entryPrice": 100.0, "stopLoss": 90.0, "takeProfit": 130.0,
                "riskReward": 3.0, "openedAt": 1000, "tp1Hit": False, "paperQuantity": 10.0}]
            logger._update_open_trades(trades, "XAUTUSD", [
                {"time": 1060, "high": 125.0, "low": 101.0},
                {"time": 1120, "high": 110.0, "low": 100.0}], current_price=100.0)
            trade = trades[0]
            self.assertEqual(trade["status"], "PARTIAL_TP1_BE")
            self.assertAlmostEqual(trade["grossPnlR"], 1.0)
            self.assertAlmostEqual(trade["grossPnlUsd"], 100.0)
            self.assertNotIn("feesUsd", trade)
            self.assertNotIn("fundingStatus", trade)

    def test_trade_logger_summary_reports_gross_pnl_only(self):
        from ict_smc_system.trade_logger import TradeLogger
        summary = TradeLogger._build_summary([{"status": "TP_HIT", "grossPnlR": 2.0,
            "grossPnlUsd": 20.0, "feesUsd": 999.0, "netPnlUsd": -979.0}])
        stats = summary["stats"]
        self.assertEqual(stats["grossR"], 2.0)
        self.assertEqual(stats["grossPnlUsd"], 20.0)
        self.assertNotIn("netR", stats)
        self.assertNotIn("netPnlUsd", stats)


    def test_trade_logger_uses_safe_paper_notional_default(self):
        import os
        import tempfile
        from unittest.mock import patch
        from ict_smc_system.trade_logger import TradeLogger

        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"))
            with patch.dict(os.environ, {"JEWELS_PAPER_NOTIONAL_USD": "not-a-number"}):
                result = logger.process_analysis(
                    symbol="XAUTUSD", current_tf="5m", current_price=100.0,
                    candles=[], kill_zone="Test",
                    execution_plan={
                        "status": "TRIGGERED", "setupType": "LONG",
                        "entryPrice": 100.0, "stopLoss": 90.0, "takeProfit": 130.0,
                        "riskReward": 3.0, "timestamp": 1000, "triggerTime": 1000
                    }
                )
            self.assertIsNotNone(result["activeTrade"])
            self.assertEqual(result["activeTrade"]["paperQuantity"], 10.0)


    def test_trade_logger_books_tp1_then_full_take_profit_for_long(self):
        import os
        import tempfile
        from ict_smc_system.trade_logger import TradeLogger

        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"), tp1_r_target=2.0, trail_trigger_r=0.0)
            trades = [{"symbol": "XAUTUSD", "status": "OPEN", "direction": "LONG",
                "entryPrice": 100.0, "stopLoss": 90.0, "takeProfit": 130.0,
                "riskReward": 3.0, "openedAt": 1000, "tp1Hit": False, "paperQuantity": 10.0}]
            changed = logger._update_open_trades(trades, "XAUTUSD", [
                {"time": 1060, "high": 121.0, "low": 101.0},
                {"time": 1120, "high": 131.0, "low": 119.0}], current_price=125.0)
            self.assertTrue(changed)
            self.assertEqual(trades[0]["status"], "TP_HIT")
            self.assertTrue(trades[0]["tp1Hit"])
            self.assertAlmostEqual(trades[0]["grossPnlR"], 2.5)
            self.assertAlmostEqual(trades[0]["grossPnlUsd"], 250.0)

    def test_trade_logger_books_tp1_then_full_take_profit_for_short(self):
        import os
        import tempfile
        from ict_smc_system.trade_logger import TradeLogger

        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"), tp1_r_target=2.0, trail_trigger_r=0.0)
            trades = [{"symbol": "XAUTUSD", "status": "OPEN", "direction": "SHORT",
                "entryPrice": 100.0, "stopLoss": 110.0, "takeProfit": 70.0,
                "riskReward": 3.0, "openedAt": 1000, "tp1Hit": False, "paperQuantity": 10.0}]
            changed = logger._update_open_trades(trades, "XAUTUSD", [
                {"time": 1060, "high": 99.0, "low": 79.0},
                {"time": 1120, "high": 81.0, "low": 69.0}], current_price=75.0)
            self.assertTrue(changed)
            self.assertEqual(trades[0]["status"], "TP_HIT")
            self.assertTrue(trades[0]["tp1Hit"])
            self.assertAlmostEqual(trades[0]["grossPnlR"], 2.5)
            self.assertAlmostEqual(trades[0]["grossPnlUsd"], 250.0)

    def test_trade_logger_persists_open_trade_across_instances(self):
        import os
        import tempfile
        from ict_smc_system.trade_logger import TradeLogger

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "trades.json")
            first = TradeLogger(path)
            first.process_analysis(
                symbol="XAUTUSD", current_tf="5m", current_price=100.0,
                candles=[], kill_zone="Test",
                execution_plan={
                    "status": "TRIGGERED", "setupType": "LONG",
                    "entryPrice": 100.0, "stopLoss": 90.0, "takeProfit": 130.0,
                    "riskReward": 3.0, "timestamp": 1000, "triggerTime": 1000
                }
            )
            restarted = TradeLogger(path)
            summary = restarted.get_summary()
            self.assertEqual(summary["stats"]["open"], 1)
            self.assertEqual(summary["trades"][0]["symbol"], "XAUTUSD")
            self.assertEqual(summary["trades"][0]["status"], "OPEN")


    def test_trade_logger_marks_short_tp1_then_breakeven(self):
        import os
        import tempfile
        from ict_smc_system.trade_logger import TradeLogger

        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"), tp1_r_target=2.0, trail_trigger_r=0.0)
            trades = [{"symbol": "XAUTUSD", "status": "OPEN", "direction": "SHORT",
                "entryPrice": 100.0, "stopLoss": 110.0, "takeProfit": 70.0,
                "riskReward": 3.0, "openedAt": 1000, "tp1Hit": False, "paperQuantity": 10.0}]
            logger._update_open_trades(trades, "XAUTUSD", [
                {"time": 1060, "high": 99.0, "low": 79.0},
                {"time": 1120, "high": 100.0, "low": 95.0}], current_price=100.0)
            self.assertEqual(trades[0]["status"], "PARTIAL_TP1_BE")
            self.assertEqual(trades[0]["stopLoss"], 100.0)
            self.assertAlmostEqual(trades[0]["grossPnlR"], 1.0)

    def test_trade_logger_deduplicates_previously_closed_signal(self):
        import os
        import tempfile
        import datetime
        from ict_smc_system.trade_logger import TradeLogger

        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"))
            yesterday = (datetime.datetime.now(datetime.timezone.utc) -
                         datetime.timedelta(days=1)).isoformat()
            old_close = int(datetime.datetime.now(datetime.timezone.utc).timestamp()) - 1801
            existing = {
                "id": "TRD-EXISTING", "sigKey": "XAUTUSD|5m|LONG|1000|90.0",
                "symbol": "XAUTUSD", "timeframe": "5m", "direction": "LONG",
                "status": "SL_HIT", "entryPrice": 100.0, "stopLoss": 90.0,
                "takeProfit": 130.0, "riskReward": 3.0, "openedAt": 1000,
                "openedAtIso": yesterday, "closedAt": old_close,
                "closedAtIso": yesterday, "grossPnlR": -1.0, "grossPnlUsd": -100.0
            }
            logger._save([existing])
            result = logger.process_analysis(
                symbol="XAUTUSD", current_tf="5m", current_price=100.0,
                candles=[], kill_zone="Test",
                execution_plan={
                    "status": "TRIGGERED", "setupType": "LONG",
                    "entryPrice": 100.0, "stopLoss": 90.0, "takeProfit": 130.0,
                    "riskReward": 3.0, "timestamp": 1000, "triggerTime": 1000
                }
            )
            self.assertEqual(result["stats"]["total"], 1)
            self.assertEqual(len(result["trades"]), 1)


    def test_trade_logger_does_not_duplicate_active_signal(self):
        import os
        import tempfile
        from ict_smc_system.trade_logger import TradeLogger

        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"))
            plan = {
                "status": "TRIGGERED", "setupType": "LONG",
                "entryPrice": 100.0, "stopLoss": 90.0, "takeProfit": 130.0,
                "riskReward": 3.0, "timestamp": 1000, "triggerTime": 1000
            }
            first = logger.process_analysis(
                symbol="XAUTUSD", current_tf="5m", current_price=100.0,
                candles=[], kill_zone="Test", execution_plan=plan
            )
            second = logger.process_analysis(
                symbol="XAUTUSD", current_tf="5m", current_price=100.0,
                candles=[], kill_zone="Test", execution_plan=plan
            )
            self.assertEqual(first["stats"]["total"], 1)
            self.assertEqual(second["stats"]["total"], 1)
            self.assertEqual(second["stats"]["open"], 1)

    def test_trade_logger_short_tp1_and_stop_same_candle_is_stop_first(self):
        import os
        import tempfile
        from ict_smc_system.trade_logger import TradeLogger

        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"))
            trades = [{"symbol": "XAUTUSD", "status": "OPEN", "direction": "SHORT",
                "entryPrice": 100.0, "stopLoss": 110.0, "takeProfit": 70.0,
                "riskReward": 3.0, "openedAt": 1000, "tp1Hit": False, "paperQuantity": 10.0}]
            logger._update_open_trades(trades, "XAUTUSD", [
                {"time": 1060, "high": 111.0, "low": 79.0}], current_price=100.0)
            self.assertEqual(trades[0]["status"], "SL_HIT")
            self.assertFalse(trades[0].get("tp1Hit", False))
            self.assertAlmostEqual(trades[0]["grossPnlR"], -1.0)

    def test_trade_logger_rejects_invalid_directional_levels(self):
        import os
        import tempfile
        from ict_smc_system.trade_logger import TradeLogger

        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"))
            result = logger.process_analysis(
                symbol="XAUTUSD", current_tf="5m", current_price=100.0,
                candles=[], kill_zone="Test",
                execution_plan={
                    "status": "TRIGGERED", "setupType": "LONG",
                    "entryPrice": 100.0, "stopLoss": 105.0, "takeProfit": 130.0,
                    "riskReward": 3.0, "timestamp": 1000, "triggerTime": 1000
                }
            )
            self.assertIsNone(result["activeTrade"])
            self.assertEqual(result["stats"]["total"], 0)



if __name__ == '__main__':
    unittest.main()
