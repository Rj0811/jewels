"""Fault injection and offline-only order-flow research regression cases."""
import asyncio
import contextlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import Mock,patch

from engine import Trade
from evidence import evidence,research_evidence,RESEARCH_DEFAULTS
from journal import Journal
from orderflow import features
from parameter_sensitivity import parse_plan,evaluate,metric_keys
from pipeline import Pipeline
from regime import Bar,classify
from runtime import Runtime
from structure import structure
from test_ablation import evidence_args
from test_candle_bridge import BASE,row,trade,timestamps
from test_history_integration import history
from test_parameter_sensitivity import plan,fixture


class ContinuityTests(unittest.TestCase):
    def test_old_gap_recovers_without_bridging(self):
        bars=[Bar(i*60,100+i*.05,101+i*.05,99+i*.05,100+i*.05)
              for i in range(500) if i!=50]
        result=structure(bars,30000)
        self.assertTrue(result["ready"])
        self.assertEqual(result,structure(bars[50:],30000))
        self.assertNotEqual(classify(bars,30000)["regime"],"unknown")
        p=Pipeline("X",.01)
        p.bars[60].extend(bars);p.now=30000
        ready=p.snapshot()["readiness"]
        self.assertFalse(ready["bars_60_contiguous"])
        self.assertEqual(ready["bars_60_contiguous_suffix_count"],449)

    def test_recent_gap_resets_bias_and_warmup(self):
        b=[Bar(i*60,100,101,99,100) for i in range(30) if i!=26]
        self.assertFalse(structure(b,1800)["ready"])
        self.assertFalse(structure([Bar(i*300,100,101,99,100) for i in range(12) if i==0 or i>=8],3600,interval=300)["ready"])
        with self.assertRaises(ValueError):
            structure(b[::-1],1800)

    def test_failed_rest_gap_releases_only_real_live_bars(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.seed_history(history(BASE),BASE)
            trade(r,10);trade(r,61);trade(r,121)
            self.assertTrue(r.release_unrepaired_gap(60,BASE+122))
            self.assertEqual(timestamps(r,60)[-2:],[BASE-60,BASE+60])
            self.assertFalse(r.pipeline.snapshot()["readiness"]["bars_60_contiguous"])
            self.assertEqual(r.pipeline.snapshot()["readiness"]["bars_60_contiguous_suffix_count"],1)
            self.assertEqual(len(r.pipeline.engine.trades),3)
            bar=[e for e in j.replay("X") if e["kind"]=="bar"][-1]
            self.assertEqual(bar["payload"]["source"],"live_trade")
            self.assertFalse(r.release_unrepaired_gap(60,BASE+123))
            r.paper=object()
            self.assertFalse(r.release_unrepaired_gap(300,BASE+123))

    def test_repair_enabled_after_failed_bootstrap(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1);r.history_repair_enabled=True
            trade(r,10);trade(r,61);trade(r,121);trade(r,241);trade(r,301)
            self.assertEqual(r.history_gaps()[60],(BASE+180,BASE+240))
            r.reconcile_history(60,BASE+180,BASE+240,[row(BASE+180)],BASE+302)
            self.assertEqual(timestamps(r,60)[-4:],[BASE+60,BASE+120,BASE+180,BASE+240])


class FakeTime:
    def __init__(self):self.elapsed=0
    def time(self):return BASE+self.elapsed
    def monotonic(self):return self.elapsed


class Socket:
    def __init__(self,clock,messages):
        self.clock=clock;self.messages=iter(messages)
    async def __aenter__(self):return self
    async def __aexit__(self,*args):return False
    async def send(self,raw):pass
    async def recv(self):
        try:elapsed,msg=next(self.messages)
        except StopIteration:raise asyncio.CancelledError
        self.clock.elapsed=elapsed
        return json.dumps(msg) if msg is not None else None


def book(t):
    return dict(type="l2_orderbook",symbol="X",timestamp=BASE+t,buy=[dict(price=99,size=1)],sell=[dict(price=100,size=1)])


class WatchdogTests(unittest.IsolatedAsyncioTestCase):
    async def scenario(self,messages,expected):
        clock=FakeTime()
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1);r.clock.observe=Mock()
            sockets=[Socket(clock,messages),Socket(clock,[])]
            with patch("runtime.time",clock),patch("websockets.connect",side_effect=sockets) as connect, \
                 contextlib.redirect_stdout(io.StringIO()),self.assertLogs(level="INFO") as logs:
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(r.run(),3)
            self.assertIn(expected,"\n".join(logs.output))
            self.assertEqual(connect.call_count,2)
            self.assertEqual(connect.call_args.kwargs["ping_interval"],5)
            self.assertEqual(connect.call_args.kwargs["ping_timeout"],5)
            self.assertEqual(connect.call_args.kwargs["close_timeout"],2)
            self.assertEqual(len([e for e in j.replay("X") if e["kind"]=="feed_reset"]),3)

    async def test_control_messages_do_not_keep_book_alive(self):
        await self.scenario([(0,book(0)),(4,{"type":"heartbeat"}),(8,{"type":"heartbeat"})],"order book stalled")

    async def test_idle_transport(self):
        await self.scenario([(0,book(0)),(8,None)],"feed idle")

    async def test_quiet_trades_with_fresh_book_no_reset_until_shutdown(self):
        clock=FakeTime()
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1);r.clock.observe=Mock()
            with patch("runtime.time",clock),patch("websockets.connect",return_value=Socket(clock,[(0,book(0)),(4,book(4)),(8,book(8)),(12,book(12))])) as connect,contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(asyncio.CancelledError):
                    await r.run()
            self.assertEqual(connect.call_count,1)
            self.assertEqual([e["kind"] for e in j.replay("X")].count("book"),4)
            self.assertFalse(any(e["kind"] in ("trade","bar") for e in j.replay("X")))

    async def test_bootstrap_failure_does_not_stop_recording(self):
        clock=FakeTime()
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1);r.clock.observe=Mock()
            with patch("runtime.time",clock),patch("history.bootstrap",side_effect=OSError("unavailable")), \
                 patch("websockets.connect",return_value=Socket(clock,[(0,book(0))])),contextlib.redirect_stdout(io.StringIO()),self.assertLogs(level="INFO") as logs:
                with self.assertRaises(asyncio.CancelledError):
                    await r.run(historical_bootstrap=True)
            self.assertIn("recording without seed","\n".join(logs.output))
            self.assertEqual([e["kind"] for e in j.replay("X")].count("book"),1)
            self.assertFalse(any(e["kind"] in ("trade","bar","candidate") for e in j.replay("X")))

    def test_fresh_receipt_with_stale_exchange_book_is_rejected(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            with self.assertRaises(ValueError):
                r.handle(book(0),BASE+6)
            self.assertEqual(list(j.replay("X")),[])


class FlowResearchTests(unittest.TestCase):
    def test_buckets_preserve_trade_totals_and_raw_price_progress(self):
        t=[Trade(90,100.01,3,"buy"),Trade(91,100.04,1,"sell"),Trade(92,100.07,4,"buy")]
        base=features(t,100,.01)
        coarse=features(t,100,.01,bucket_ticks=5)
        self.assertEqual([x["price"] for x in coarse["levels"]],[100,100.05])
        for k in ("count","volume","delta","delta_fraction","vwap","price_change"):
            self.assertEqual(base[k],coarse[k])
        self.assertEqual(features(t,100,.01,bucket_ticks=1),base)
        # Grouping by 10 ticks must not increase the two-tick absorption range.
        many=[Trade(80+i,100.01 if i%2 else 100.04,2,"buy") for i in range(20)]
        self.assertIsNone(research_evidence(many,100,.01,{"footprint_bucket_ticks":10})["absorption_candidate"])

    def test_longer_window_and_separate_previous_window(self):
        t=[Trade(100+i,100,2,"buy") for i in range(20)]
        self.assertFalse(evidence(t,200,.01)["ready"])
        long=research_evidence(t,200,.01,{"evidence_window":120})
        self.assertTrue(long["ready"]);self.assertEqual(long["previous"]["count"],0)
        self.assertEqual(research_evidence(t,200,.01,{}),evidence(t,200,.01))

    def test_plan_validation_and_holdout_metrics(self):
        p=plan();p["variants"]["lower_delta"]["evidence_window"]=120
        self.assertEqual(len(parse_plan(p)),3)
        folds=evaluate([fixture()],p,100,220)
        self.assertIn("completed_max_drawdown_points",folds[0]["holdout_baseline"]["metrics"])
        self.assertEqual(folds[0]["selection"]["selected"],"lower_delta")
        self.assertTrue(folds[0]["deterioration_warning"])
        for bad in (True,0,181):
            p["variants"]["lower_delta"]["evidence_window"]=bad
            with self.assertRaises(ValueError):parse_plan(p)
        p=plan();p["variants"]["lower_delta"]=dict(p["baseline"],**RESEARCH_DEFAULTS)
        with self.assertRaises(ValueError):parse_plan(p)
        example=json.loads(Path(__file__).with_name("xautusd_flow_sensitivity.example.json").read_text())
        self.assertEqual(len(parse_plan(example)),13)
        self.assertIn("completed_max_drawdown_points",metric_keys(example))

    def test_offline_recomputes_flow_and_keeps_public_snapshot_baseline(self):
        p=Pipeline("X",.5,profile_seconds=1)
        p.ingest(dict(seq=1,symbol="X",kind="trade",observed_ts=100,exchange_ts=100,payload=dict(price=100,size=1,side="buy")))
        p.ingest(dict(seq=2,symbol="X",kind="book",observed_ts=120,exchange_ts=120,payload=dict(buy=[dict(price=99.5,size=1)],sell=[dict(price=100,size=1)])))
        args=evidence_args(flow=dict(delta_fraction=.15,buy_stacks=[[1,2,3]],sell_stacks=[]))
        normal=dict(args["evidence"],current=args["flow"])
        variant=dict(normal,current=dict(args["flow"],delta_fraction=.3))
        with patch("pipeline.classify",return_value=args["regime"]),patch("pipeline.structure",return_value=args["structure"]), \
             patch("pipeline.evidence",return_value=normal),patch("pipeline.research_evidence",return_value=variant) as spy, \
             patch("pipeline.profile",return_value=args["auction"]),patch.object(p.depth,"snapshot",return_value=args["liquidity"]):
            out=p.parameter_snapshot({"base":{},"a":{"evidence_window":120},"b":{"evidence_window":120,"min_delta_fraction":.25}})
            self.assertIsNone(out["parameter_candidates"]["base"])
            self.assertIsNotNone(out["parameter_candidates"]["a"])
            self.assertIsNotNone(out["parameter_candidates"]["b"])
            self.assertEqual(spy.call_count,1)
            self.assertIsNone(p.snapshot()["candidate"])
            self.assertEqual(spy.call_count,1)


if __name__=="__main__":unittest.main()
