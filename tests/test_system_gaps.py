import json
import os
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

from ict_smc_system.analyzer import QuantAnalyzer
from ict_smc_system.opportunity_manager import OpportunityRiskManager
from ict_smc_system.regime_engine import DataDrivenTradeScorer
from ict_smc_system.scalping_engine import ScalpingStrategyEngine
from ict_smc_system.strategy_signal import StrategySignal
from ict_smc_system.telegram_bot import TelegramNotifier
from ict_smc_system.trade_logger import TradeLogger


class TestSystemGaps(unittest.TestCase):
    def test_blocking_pois_and_midpoint_limit_entry_in_scalping(self):
        index = pd.date_range("2026-04-01", periods=6, freq="1min", tz="UTC")
        rows = [
            {"open": 100, "high": 101, "low": 99, "close": 100},
            {"open": 100, "high": 102, "low": 99, "close": 101},
            {"open": 101, "high": 104, "low": 101, "close": 103},
            {"open": 102, "high": 103, "low": 100.5, "close": 101.5},
            {"open": 101, "high": 103, "low": 100, "close": 102},
            {"open": 103, "high": 106, "low": 102.5, "close": 105.5},
        ]
        frame = pd.DataFrame(rows, index=index)
        zone = {"type": "bullish", "low": 101, "high": 102,
                "time": int(index[2].timestamp()), "broken": False, "mitigated": False}
        swept = {"type": "sell_side", "price": 99, "time": int(index[4].timestamp()), "swept": True}
        target = {"type": "buy_side", "price": 116, "swept": False}
        mss = {"type": "CHoCH", "direction": "bullish", "index": 1, "time": int(index[1].timestamp())}

        base_kwargs = {
            "context_5m": {"structure": {"trend": "bullish"}},
            "setup_3m": {"structure": {"trend": "bullish"}},
            "execution_1m_df": frame,
            "execution_1m": {"structure": {"events": [mss]}, "fvg": [zone], "liquidityPools": [swept, target]},
            "current_price": float(frame.close.iloc[-1]),
            "curr_atr": 2.0,  # candle_range=3.5 > 1.2 * 2.0 -> snaps to 50% FVG midpoint (101.5)
        }
        plan = ScalpingStrategyEngine().generate_signal(**base_kwargs)
        self.assertIsNotNone(plan)
        self.assertAlmostEqual(plan["entryPrice"], 101.5, places=4)

        # Opposing bearish POI sitting just above entry (within 0.5 * risk) blocks the long
        blocked = ScalpingStrategyEngine().generate_signal(
            **base_kwargs,
            blocking_pois=[{"direction": "bearish", "low": 101.6, "high": 102.5}],
        )
        self.assertIsNone(blocked)

    def test_opportunity_manager_allows_unlimited_daily_trades_when_unset(self):
        mgr = OpportunityRiskManager(max_open_positions=1, max_trades_per_day=None)
        sig = StrategySignal(
            strategy="reversal", direction="LONG", status="TRIGGERED_MSNR",
            execution_timeframe="5m", entry_price=100.0, stop_loss=95.0,
            take_profit=110.0, risk_reward=2.0, trigger_time=1000, timestamp=1000,
        )
        cands = mgr.aggregate([sig])
        approved = mgr.select_paper_candidate(cands, open_positions=0, trades_today=15, in_cooldown=False)
        self.assertIsNotNone(approved)
        self.assertTrue(approved["riskApproved"])

        # Open position still blocks new entry
        self.assertIsNone(mgr.select_paper_candidate(cands, open_positions=1, trades_today=0, in_cooldown=False))

    def test_trade_logger_allows_more_than_two_trades_per_day_in_paper_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "trades.json")
            logger = TradeLogger(path)
            now_dt = pd.Timestamp.now(tz="UTC")
            today_iso = now_dt.isoformat()
            old_ts = int(now_dt.timestamp()) - 3600
            # Pre-seed 2 closed trades today (outside 20m cooldown)
            logger._save([
                {"id": "TRD-1", "sigKey": "k1", "symbol": "XAUTUSD", "status": "TP_HIT",
                 "openedAtIso": today_iso, "closedAt": old_ts, "closedAtIso": today_iso, "grossPnlR": 2.0},
                {"id": "TRD-2", "sigKey": "k2", "symbol": "XAUTUSD", "status": "SL_HIT",
                 "openedAtIso": today_iso, "closedAt": old_ts, "closedAtIso": today_iso, "grossPnlR": -1.0},
            ])
            res = logger.process_analysis(
                symbol="XAUTUSD", current_tf="5m", current_price=3700.0, candles=[], kill_zone="NY Open",
                execution_plan={
                    "setupType": "LONG", "status": "TRIGGERED_MSNR", "entryPrice": 3700.0,
                    "stopLoss": 3690.0, "takeProfit": 3720.0, "riskReward": "2.00 R",
                    "triggerTime": int(now_dt.timestamp()), "timestamp": int(now_dt.timestamp()),
                },
            )
            self.assertFalse(res["dailyLimitReached"])
            self.assertIsNotNone(res["activeTrade"])
            self.assertEqual(res["stats"]["total"], 3)

    def test_data_driven_trade_scorer_trains_on_csv_and_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = os.path.join(tmp, "sim.csv")
            journal_path = os.path.join(tmp, "trades.json")
            rows = []
            for i in range(12):
                rows.append({
                    "signal_type": "BUY" if i % 2 == 0 else "SELL",
                    "entry_time": f"2026-10-01 {10 + (i % 8):02d}:00:00+00:00",
                    "entry_price": 3700.0,
                    "initial_sl": 3690.0 if i % 2 == 0 else 3710.0,
                    "planned_rr": 2.2,
                    "r_multiple": 2.0 if i % 2 == 0 else -1.0,
                    "is_closed": True,
                })
            pd.DataFrame(rows).to_csv(csv_path, index=False)
            with open(journal_path, "w", encoding="utf-8") as f:
                json.dump([{
                    "status": "TP_HIT", "entryPrice": 3700.0, "initialStopLoss": 3692.0,
                    "riskReward": 2.5, "direction": "LONG", "openedAtIso": "2026-12-01T13:00:00+00:00",
                    "grossPnlR": 2.5,
                }], f)

            scorer = DataDrivenTradeScorer()
            fit_res = scorer.fit_from_csv(csv_path, journal_path=journal_path)
            self.assertTrue(fit_res["fitted"])
            self.assertEqual(fit_res["samples"], 13)
            prob = scorer.predict_win_probability(2.2, 3700.0, 3690.0, "LONG", 13)
            self.assertGreaterEqual(prob, 0.0)
            self.assertLessEqual(prob, 1.0)

    def test_telegram_alert_formats_tp1_only_above_2r(self):
        notifier = TelegramNotifier()
        notifier.enabled = True
        sent = []
        with patch.object(notifier, "send_message", side_effect=lambda msg, **kw: sent.append(msg)):
            notifier.notify_trade_opened({
                "symbol": "XAUTUSD", "direction": "LONG", "entryPrice": 3700.0,
                "stopLoss": 3690.0, "takeProfit": 3710.0, "riskReward": 1.00, "timeframe": "5m",
            })
            notifier.notify_trade_opened({
                "symbol": "XAUTUSD", "direction": "LONG", "entryPrice": 3700.0,
                "stopLoss": 3690.0, "takeProfit": 3720.0, "riskReward": 2.00, "timeframe": "5m",
            })
            notifier.notify_trade_closed({
                "symbol": "XAUTUSD", "direction": "LONG", "entryPrice": 3700.0,
                "exitPrice": 3718.0, "status": "PARTIAL_TP1_TRAIL", "pnlR": 1.00,
            })
        self.assertNotIn("TP1 (50% + CTC)", sent[0])
        self.assertIn("3,710.0000", sent[0])
        self.assertIn("TP1 (50% + CTC)", sent[1])
        self.assertIn("Trail SL (+1.00 R)", sent[1])
        self.assertIn("3,720.0000", sent[1])
        self.assertIn("TRAILED PROFIT LOCKED", sent[2])
        self.assertIn("+1.00 R", sent[2])

    def test_analyzer_passes_15m_msnr_to_pro_brain_and_parses_rr_string(self):
        qa = QuantAnalyzer()
        base_ts = int(pd.Timestamp("2026-12-01 08:00:00+00:00").timestamp())
        candles_5m = [
            {"time": base_ts + i * 300, "open": 3700.0, "high": 3702.0, "low": 3699.0, "close": 3701.0, "volume": 10}
            for i in range(25)
        ]
        candles_15m = [
            {"time": base_ts + i * 900, "open": 3700.0, "high": 3705.0, "low": 3698.0, "close": 3702.0, "volume": 30}
            for i in range(15)
        ]
        candles_4h = [
            {"time": base_ts - 14400 * (25 - i), "open": 4100.0, "high": 4110.0, "low": 4095.0, "close": 4105.0, "volume": 100}
            for i in range(25)
        ]

        captured_msnr_tfs = set()
        fake_plan = {
            "playbook": "MSNR_QML_REACTION", "strategy": "reversal", "setupType": "LONG",
            "status": "TRIGGERED_MSNR", "entryPrice": 3701.0, "stopLoss": 3695.0,
            "takeProfit": 3716.0, "riskReward": "2.50 R", "tf": "5m",
            "executionTimeframe": "5m", "triggerTime": candles_5m[-1]["time"],
            "timestamp": candles_5m[-1]["time"], "confluences": ["FRESH V_SUPPORT"],
            "rationale": "Test 15m MSNR",
        }

        def _capture_eval(**kwargs):
            for m in kwargs.get("all_msnr", []):
                captured_msnr_tfs.add(str(m.get("tf", "")).lower())
            return {"context": {"activePlaybook": "MSNR_QML_REACTION"}, "candidates": [fake_plan], "bestPlan": fake_plan}

        fake_15m_msnr = [{"type": "V_SUPPORT", "status": "FRESH", "direction": "bullish",
                          "price": 3700.0, "wickPrice": 3698.0, "tf": "15m", "broken": False}]
        orig_analyze_tf = qa.analyze_tf

        def _patched_analyze_tf(df, tf_label="15m"):
            res = orig_analyze_tf(df, tf_label)
            if tf_label == "15m":
                res["msnrLevels"] = fake_15m_msnr
            return res

        with patch.object(qa, "analyze_tf", side_effect=_patched_analyze_tf):
            with patch.object(qa.pro_brain, "evaluate", side_effect=_capture_eval):
                out = qa.run_full_analysis(candles_5m, {"5m": candles_5m, "15m": candles_15m, "4h": candles_4h}, "5m")

        self.assertIn("15m", captured_msnr_tfs)
        self.assertIsNotNone(out["executionPlan"])
        self.assertIn("winProbability", out["executionPlan"])

    def test_trade_logger_does_not_replay_pre_tp1_candles_for_breakeven_and_computes_usd(self):
        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"))
            # SHORT opened at 1000 (entry=100, initialSL=110, TP=80 -> TP1=90 (+1R), trailTrigger=85 (+1.5R)).
            # Candle 1 (1060) bounced near entry (high=102) BEFORE TP1 hit at 1120 (low=88 -> +1.2R, stays CTC!).
            candles = [
                {"time": 1060, "high": 102.0, "low": 95.0},
                {"time": 1120, "high": 99.0, "low": 88.0},
            ]
            trades = [{
                "symbol": "XAUTUSD", "status": "OPEN", "direction": "SHORT",
                "entryPrice": 100.0, "stopLoss": 110.0, "initialStopLoss": 110.0,
                "takeProfit": 80.0, "riskReward": 2.0, "openedAt": 1000,
                "tp1Hit": False, "paperQuantity": 10.0,
            }]
            # Scan 1: hits 1:1 TP1 at 1120 (low=88 <= 90, > 85 trail trigger), moves SL to CTC (100.0), remains OPEN
            logger._update_open_trades(trades, "XAUTUSD", candles, current_price=89.0)
            self.assertEqual(trades[0]["status"], "OPEN")
            self.assertTrue(trades[0]["tp1Hit"])
            self.assertFalse(trades[0].get("trailLocked", False))
            self.assertEqual(trades[0]["tp1HitAt"], 1120)
            self.assertEqual(trades[0]["stopLoss"], 100.0)

            # Scan 2 (next minute with same history): must NOT falsely close on candle 1060!
            logger._update_open_trades(trades, "XAUTUSD", candles, current_price=89.0)
            self.assertEqual(trades[0]["status"], "OPEN")

            # Scan 3: a NEW candle after tp1HitAt (1180) returns to entry -> closes as PARTIAL_TP1_BE (+0.5R, +$50)
            candles.append({"time": 1180, "high": 100.5, "low": 92.0})
            logger._update_open_trades(trades, "XAUTUSD", candles, current_price=100.0)
            self.assertEqual(trades[0]["status"], "PARTIAL_TP1_BE")
            self.assertAlmostEqual(trades[0]["grossPnlR"], 0.5)
            self.assertAlmostEqual(trades[0]["grossPnlUsd"], 50.0)

    def test_trade_logger_allows_opposite_direction_while_blocking_same_direction_stack(self):
        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"))
            now_ts = int(pd.Timestamp.now(tz="UTC").timestamp())

            # Open initial SHORT trade
            res1 = logger.process_analysis(
                symbol="XAUTUSD", current_tf="5m", current_price=3670.0, candles=[],
                kill_zone="NY Open", execution_plan=None,
                strategy_signals=[{
                    "strategy": "reversal", "direction": "SHORT", "status": "TRIGGERED_MSNR",
                    "executionTimeframe": "5m", "entryPrice": 3670.0, "stopLoss": 3690.0,
                    "takeProfit": 3630.0, "riskReward": 2.0, "triggerTime": now_ts - 600,
                    "timestamp": now_ts - 600,
                }],
            )
            self.assertEqual(res1["stats"]["open"], 1)
            self.assertEqual(res1["activeTrade"]["direction"], "SHORT")

            # Another SHORT signal while SHORT is open must NOT stack, while LONG must open!
            res2 = logger.process_analysis(
                symbol="XAUTUSD", current_tf="5m", current_price=3660.0, candles=[],
                kill_zone="London Open", execution_plan=None,
                strategy_signals=[
                    {
                        "strategy": "reversal", "direction": "SHORT", "status": "TRIGGERED_MSNR",
                        "executionTimeframe": "5m", "entryPrice": 3665.0, "stopLoss": 3685.0,
                        "takeProfit": 3625.0, "riskReward": 2.0, "triggerTime": now_ts - 300,
                        "timestamp": now_ts - 300,
                    },
                    {
                        "strategy": "reversal", "direction": "LONG", "status": "TRIGGERED_MSNR",
                        "executionTimeframe": "5m", "entryPrice": 3660.0, "stopLoss": 3645.0,
                        "takeProfit": 3690.0, "riskReward": 2.0, "triggerTime": now_ts - 300,
                        "timestamp": now_ts - 300,
                    },
                ],
            )
            self.assertEqual(res2["stats"]["open"], 2)
            self.assertEqual(res2["stats"]["total"], 2)
            self.assertEqual(sorted(t["direction"] for t in res2["activeTrades"]), ["LONG", "SHORT"])

            # A third setup (LONG) while both SHORT and LONG are open must be blocked
            res3 = logger.process_analysis(
                symbol="XAUTUSD", current_tf="5m", current_price=3665.0, candles=[],
                kill_zone="London Open", execution_plan=None,
                strategy_signals=[{
                    "strategy": "continuation", "direction": "LONG", "status": "TRIGGERED_CONTINUATION",
                    "executionTimeframe": "5m", "entryPrice": 3665.0, "stopLoss": 3650.0,
                    "takeProfit": 3695.0, "riskReward": 2.0, "triggerTime": now_ts,
                    "timestamp": now_ts,
                }],
            )
            self.assertEqual(res3["stats"]["total"], 2)
            self.assertEqual(res3["stats"]["open"], 2)

    def test_shadow_strategy_tracker_logs_all_strategies_and_computes_per_strategy_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"))
            now_ts = int(pd.Timestamp.now(tz="UTC").timestamp())
            with patch("ict_smc_system.trade_logger.telegram_notifier") as tg_mock:
                res = logger.process_analysis(
                    symbol="XAUTUSD",
                    current_tf="5m",
                    current_price=3680.0,
                    candles=[],
                    kill_zone="NY Open",
                    execution_plan=None,
                    strategy_signals=[
                        {
                            "strategy": "reversal", "direction": "LONG", "status": "TRIGGERED_MSNR",
                            "executionTimeframe": "5m", "entryPrice": 3680.0, "stopLoss": 3670.0,
                            "takeProfit": 3700.0, "riskReward": 2.0, "triggerTime": now_ts - 600,
                            "timestamp": now_ts - 600,
                            "metadata": {"playbook": "MSNR_QML_REACTION", "htfZone": "FRESH QML (3678.0)", "ltfTrigger": "Fresh 15M QML Rejection"},
                        },
                        {
                            "strategy": "continuation", "direction": "LONG", "status": "TRIGGERED_CONTINUATION",
                            "executionTimeframe": "5m", "entryPrice": 3681.0, "stopLoss": 3671.0,
                            "takeProfit": 3701.0, "riskReward": 2.0, "triggerTime": now_ts - 600,
                            "timestamp": now_ts - 600,
                            "metadata": {"htfZone": "15m FVG", "ltfTrigger": "5m Continuation"},
                        },
                        {
                            "strategy": "scalping", "direction": "SHORT", "status": "TRIGGERED_SCALP",
                            "executionTimeframe": "1m", "entryPrice": 3680.0, "stopLoss": 3685.0,
                            "takeProfit": 3670.0, "riskReward": 2.0, "triggerTime": now_ts - 600,
                            "timestamp": now_ts - 600,
                            "metadata": {"htfZone": "5m Sweep", "ltfTrigger": "1m MSS"},
                        },
                    ],
                )

                # Paper account admits 1 highest-priority execution per cycle (MSNR_QML_REACTION LONG)
                # and notifies Telegram once, while strategyTrades tracks all 3 strategies independently.
                self.assertEqual(res["stats"]["open"], 1)
                self.assertEqual(tg_mock.notify_trade_opened.call_count, 1)
                tags = {t["strategyTag"] for t in res["strategyTrades"]}
                self.assertEqual(tags, {"MSNR_QML_REACTION", "CONTINUATION", "SCALPING"})

                # Subsequent candle hits TP on LONG (3705) and SL on SHORT (3686) without extra Telegram alerts for shadow trades
                res2 = logger.process_analysis(
                    symbol="XAUTUSD",
                    current_tf="5m",
                    current_price=3705.0,
                    candles=[{"time": now_ts - 300, "high": 3705.0, "low": 3675.0}, {"time": now_ts - 240, "high": 3705.0, "low": 3686.0}],
                    kill_zone="NY Open",
                    execution_plan=None,
                    strategy_signals=[],
                )
                by_strat = {r["strategy"]: r for r in res2["strategyStats"]}
                self.assertEqual(by_strat["MSNR_QML_REACTION"]["wins"], 1)
                self.assertEqual(by_strat["CONTINUATION"]["wins"], 1)
                # 50% booked at 1:1 (+1.0R) + 50% booked at 1:2 TP (+2.0R) = +1.50R blended
                self.assertAlmostEqual(by_strat["CONTINUATION"]["grossR"], 1.5)
                self.assertEqual(by_strat["SCALPING"]["losses"], 1)
                self.assertAlmostEqual(by_strat["SCALPING"]["grossR"], -1.0)
                # Shadow trades must NEVER fire notify_trade_closed on CONTINUATION / SCALPING
                self.assertEqual(tg_mock.notify_trade_closed.call_count, 1)

    def test_one_to_one_ctc_and_15r_trail_to_1_to_2_outcomes(self):
        with tempfile.TemporaryDirectory() as tmp:
            logger = TradeLogger(os.path.join(tmp, "trades.json"))
            with patch("ict_smc_system.trade_logger.telegram_notifier") as tg_mock:
                # 1) LONG reaches +1.0R -> CTC, then +1.5R -> trails SL to +1.0R, then hits trailed SL -> PARTIAL_TP1_TRAIL (+1.0R)
                t_trail = [{
                    "symbol": "XAUTUSD", "status": "OPEN", "direction": "LONG",
                    "entryPrice": 3600.0, "stopLoss": 3590.0, "initialStopLoss": 3590.0,
                    "takeProfit": 3620.0, "riskReward": 2.0, "openedAt": 1000,
                    "tp1Hit": False, "paperQuantity": 10.0,
                }]
                # Bar 1 hits 1:1 (3610) -> SL moves to CTC (3600)
                logger._update_open_trades(t_trail, "XAUTUSD", [{"time": 1060, "high": 3611.0, "low": 3599.0}], current_price=3611.0)
                self.assertTrue(t_trail[0]["tp1Hit"])
                self.assertFalse(t_trail[0].get("trailLocked", False))
                self.assertEqual(t_trail[0]["stopLoss"], 3600.0)
                tg_mock.notify_tp1_secured.assert_called_once()

                # Bar 2 hits +1.5R (3615) -> SL trails to +1.0R (3610)
                logger._update_open_trades(t_trail, "XAUTUSD", [{"time": 1120, "high": 3616.0, "low": 3602.0}], current_price=3616.0)
                self.assertTrue(t_trail[0]["trailLocked"])
                self.assertEqual(t_trail[0]["stopLoss"], 3610.0)
                tg_mock.notify_trail_locked.assert_called_once()

                # Bar 3 pulls back to trailed SL (3610) -> PARTIAL_TP1_TRAIL (+1.0R, +$100)
                logger._update_open_trades(t_trail, "XAUTUSD", [{"time": 1180, "high": 3612.0, "low": 3609.0}], current_price=3609.5)
                self.assertEqual(t_trail[0]["status"], "PARTIAL_TP1_TRAIL")
                self.assertAlmostEqual(t_trail[0]["grossPnlR"], 1.0)
                self.assertAlmostEqual(t_trail[0]["grossPnlUsd"], 100.0)

                # 2) LONG hits 1:1 then reaches 1:2 TP -> TP_HIT (+1.50R)
                t_tp2 = [{
                    "symbol": "XAUTUSD", "status": "OPEN", "direction": "LONG",
                    "entryPrice": 3600.0, "stopLoss": 3590.0, "initialStopLoss": 3590.0,
                    "takeProfit": 3620.0, "riskReward": 2.0, "openedAt": 2000,
                    "tp1Hit": False, "paperQuantity": 10.0,
                }]
                logger._update_open_trades(
                    t_tp2, "XAUTUSD",
                    [{"time": 2060, "high": 3612.0, "low": 3599.0}, {"time": 2120, "high": 3621.0, "low": 3605.0}],
                    current_price=3620.5,
                )
                self.assertEqual(t_tp2[0]["status"], "TP_HIT")
                self.assertAlmostEqual(t_tp2[0]["grossPnlR"], 1.5)
                self.assertAlmostEqual(t_tp2[0]["grossPnlUsd"], 150.0)

                summary = TradeLogger._build_summary([t_trail[0], t_tp2[0]])
                self.assertEqual(summary["stats"]["wins"], 2)
                self.assertEqual(summary["stats"]["fullWins"], 1)
                self.assertEqual(summary["stats"]["partialWins"], 1)
                self.assertAlmostEqual(summary["stats"]["grossR"], 2.5)

    def test_server_closed_candles_and_forming_signal_filter(self):
        from server import _closed_candles, _is_forming_signal

        now_ts = 1_800_000_180  # 3 minutes into the 5m bar opened at 1_800_000_000
        bars = [
            {"time": 1_799_999_400, "close": 3680.0},
            {"time": 1_799_999_700, "close": 3682.0},
            {"time": 1_800_000_000, "close": 3685.0},  # forming (180s < 300s)
        ]
        closed = _closed_candles(bars, "5m", now_ts)
        self.assertEqual(len(closed), 2)
        self.assertEqual(closed[-1]["time"], 1_799_999_700)

        # At exact close (300s later), that bar is retained
        self.assertEqual(len(_closed_candles(bars, "5m", 1_800_000_300)), 3)

        # Forming TRIGGERED signal is blocked; closed TRIGGERED signal passes
        self.assertTrue(_is_forming_signal({"status": "TRIGGERED_MSNR", "triggerTime": 1_800_000_000, "tf": "5m"}, "5m", now_ts))
        self.assertFalse(_is_forming_signal({"status": "TRIGGERED_MSNR", "triggerTime": 1_799_999_700, "tf": "5m"}, "5m", now_ts))


if __name__ == "__main__":
    unittest.main()
