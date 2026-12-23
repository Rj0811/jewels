import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from journal import Journal
from paper_replay import run,parse_config,_daily


def config(**kw):
    c=dict(equity=10000,point_value=1,quantity_step=1,min_quantity=1,max_quantity=100,cost_per_unit=.1)
    c.update(kw)
    return c


class FakePipeline:
    def __init__(self,*args,**kw):
        self.t=0
    def reset(self):
        pass
    def ingest(self,event):
        self.t=event["observed_ts"]
    def snapshot(self):
        c=dict(model="test",side="BUY",trigger_ts=100,observed_ts=self.t,entry_reference=100,
               stop_reference=96,target_reference=110,executable=False) if self.t in (101,103) else None
        return {"candidate":c}


class PaperReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"market.sqlite"

    def write(self,*,reset=None,insufficient=False,partial=False,gap=False,invalid=False,
              ):
        base=100
        with Journal(self.path) as j:
            for i in range(21):
                t=base+i
                if i==0 or i==reset:
                    j.append("X","feed_reset",t,{"reason":"session_start" if i==0 else "feed_interrupted"},observed_ts=t)
                if i==0:
                    j.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)
                if gap and 3<=i<=8:
                    continue
                bid=110 if i>=4 else 99
                if partial and i>=6:
                    bid=109
                ask=bid if invalid and i==5 else bid+1
                bqty=4 if partial and i==5 else 8 if partial and i>=6 else 30
                aqty=2 if insufficient and i==2 else 30
                j.append("X","book",t,{"buy":[dict(price=bid,size=bqty)],
                         "sell":[dict(price=ask,size=aqty)]},observed_ts=t)
                # Persisted signals are deliberately ignored.
                if i==1:
                    j.append("X","candidate",t,dict(model="old",side="SELL",trigger_ts=t,observed_ts=t),observed_ts=t)
        return base

    def simulate(self,*,cfg=None,**kw):
        settings=dict(start=100,end=120,target=10,stop=4,cadence=1,min_closed=1)
        settings.update(kw)
        with patch("paper_replay.Pipeline",FakePipeline):
            return run(self.path,"X",1,config() if cfg is None else cfg,**settings)

    def test_deterministic_read_only_depth_run(self):
        self.write()
        before=self.path.read_bytes()
        a=self.simulate()
        b=self.simulate()
        self.assertEqual(a,b)
        self.assertEqual(before,self.path.read_bytes())
        self.assertTrue(a["eligible"])
        r=a["validation"]
        self.assertTrue(r["validation_complete"])
        self.assertTrue(r["sample_minimum_met"])
        self.assertEqual(r["counts"]["unique_candidates"],1)
        self.assertEqual(r["entries"][0]["ts"],102)
        self.assertEqual(r["entries"][0]["quantity"],12)
        self.assertTrue(r["entries"][0]["depth_required"])
        self.assertEqual(r["closed_positions"][0]["exit_ts"],105)
        self.assertEqual(r["closed_positions"][0]["reason"],"target")
        self.assertAlmostEqual(r["performance"]["closed_equity"],10118.8)
        self.assertAlmostEqual(r["performance"]["daily_observations"][0]["modeled_cost_account_units"],1.2)
        self.assertFalse(a["execution_enabled"])
        self.assertIsNone(a["live_probability"])

    def test_insufficient_entry_depth_denied_without_retry(self):
        self.write(insufficient=True)
        r=self.simulate()["validation"]
        self.assertEqual(r["counts"]["risk_checks"],1)
        self.assertEqual(r["counts"]["risk_denials"],1)
        self.assertEqual(r["counts"]["entries"],0)
        self.assertTrue(r["validation_complete"])
        self.assertFalse(r["sample_minimum_met"])
        self.assertEqual(r["performance"]["observed_days_without_exits"],1)

    def test_partial_exit_consumes_new_book_and_latched_reason(self):
        self.write(partial=True)
        r=self.simulate()["validation"]
        p=r["closed_positions"][0]
        self.assertEqual(r["counts"]["partial_exit_events"],1)
        self.assertEqual([float(x["quantity"]) for x in p["exit_legs"]],[4,8])
        self.assertEqual(p["reason"],"target")
        self.assertEqual(p["exit_ts"],106)
        self.assertAlmostEqual(p["exit"],(4*110+8*109)/12)
        self.assertAlmostEqual(p["net"],110.8)

    def test_reset_with_open_position_stops_without_fabricating_exit(self):
        self.write(reset=4)
        r=self.simulate()["validation"]
        self.assertFalse(r["validation_complete"])
        self.assertFalse(r["sample_minimum_met"])
        self.assertEqual(r["halt"]["reason"],"feed reset with unresolved position")
        self.assertEqual(r["counts"]["closed_positions"],0)
        self.assertIsNotNone(r["open_position"])
        self.assertEqual(r["performance"]["closed_equity"],10000)

    def test_flat_reset_cancels_pending(self):
        self.write(reset=2)
        r=self.simulate()["validation"]
        self.assertTrue(r["validation_complete"])
        self.assertEqual(r["counts"]["pending_cancelled_discontinuity"],1)
        self.assertEqual(r["counts"]["entries"],0)

    def test_book_gap_with_open_position_halts(self):
        self.write(gap=True)
        r=self.simulate()["validation"]
        self.assertEqual(r["halt"]["reason"],"stale book or gap with unresolved position")
        self.assertEqual(r["counts"]["book_gaps"],1)
        self.assertIsNotNone(r["open_position"])
        self.assertEqual(r["counts"]["closed_positions"],0)

    def test_no_execution_on_same_book_even_zero_latency(self):
        self.write()
        r=self.simulate(entry_latency=0)["validation"]
        self.assertEqual(r["entries"][0]["ts"],102)

    def test_end_boundary_never_uses_later_quotes(self):
        self.write()
        r=self.simulate(end=104)["validation"]
        self.assertFalse(r["validation_complete"])
        self.assertIsNotNone(r["open_position"])
        self.assertEqual(r["counts"]["closed_positions"],0)
        self.assertEqual(r["last_processed_observed"],103)

    def test_short_window_pending_explicitly_unfilled(self):
        self.write()
        r=self.simulate(end=102)["validation"]
        self.assertTrue(r["pending_unfilled"])
        self.assertEqual(r["counts"]["entries"],0)
        self.assertFalse(r["sample_minimum_met"])

    def test_prior_window_candidates_never_enter(self):
        self.write()
        r=self.simulate(start=104)["validation"]
        self.assertEqual(r["counts"]["entries"],0)
        self.assertEqual(r["counts"]["unique_candidates"],0)

    def test_real_pipeline_no_fabricated_warmup_signals(self):
        self.write()
        r=run(self.path,"X",1,config(),start=100,end=120,target=10,stop=4,cadence=1)
        self.assertTrue(r["validation"]["validation_complete"])
        self.assertEqual(r["validation"]["counts"]["entries"],0)
        self.assertFalse(r["validation"]["sample_minimum_met"])

    def test_invalid_market_audit_blocks_all_simulation(self):
        self.write(invalid=True)
        r=self.simulate()
        self.assertFalse(r["eligible"])
        self.assertNotIn("validation",r)

    def test_truncated_window_not_counted_as_complete(self):
        self.write()
        r=self.simulate(end=121)
        self.assertFalse(r["eligible"])
        self.assertIn("not bounded",r["reason"])

    def test_explicit_contract_and_risk_config_validation(self):
        for cfg in ({},config(equity=-1),config(limits={"max_trades":1.5}),config(linear_fee_rate=.001),
                    config(slippage_points=1),config(exit_latency_seconds=5)):
            with self.subTest(cfg=cfg),self.assertRaises(ValueError):
                parse_config(cfg)
        self.assertEqual(parse_config(config(linear_fee_rate=.001,verified_linear_quote_settlement=True))["linear_fee_rate"],.001)
        self.write()
        with self.assertRaisesRegex(ValueError,"net reward/risk"):
            self.simulate(stop=5)

    def test_daily_trade_limit_blocks_second_setup(self):
        self.write()
        class SecondSetup(FakePipeline):
            def snapshot(self):
                if self.t==109:
                    return {"candidate":dict(model="test",side="BUY",trigger_ts=108,observed_ts=109,
                            entry_reference=111,stop_reference=107,target_reference=121,executable=False)}
                return super().snapshot()
        with patch("paper_replay.Pipeline",SecondSetup):
            r=run(self.path,"X",1,config(limits={"max_trades":1}),start=100,end=120,
                  target=10,stop=4,cadence=1,min_closed=1)["validation"]
        self.assertEqual(r["counts"]["entries"],1)
        self.assertEqual(r["risk_denials"]["trade or loss streak limit"],1)

    def test_daily_summary_includes_observed_zero_exit_days_and_cross_day_trade(self):
        books={"1970-01-01":dict(count=10,first=86390,last=86399),
               "1970-01-02":dict(count=20,first=86400,last=86420),
               "1970-01-03":dict(count=5,first=172800,last=172804)}
        entries=[dict(ts=86399)]
        exits=[dict(candidate_id="c",exit_ts=86401,net_points=11,net=22,quantity=2,
                    realized_cost_per_unit=1,reason="target")]
        r=_daily(entries,exits,books,100,10)
        self.assertEqual(r["observed_book_days"],3)
        self.assertEqual(r["observed_days_without_exits"],2)
        self.assertEqual(r["days_with_exits"],1)
        self.assertEqual(r["objective_rate_observed_book_days"],1/3)
        self.assertEqual(r["daily_observations"][0]["entries"],1)
        self.assertEqual(r["daily_observations"][1]["closed_equity"],122)
        self.assertEqual(r["daily_observations"][2]["net_account_units"],0)

    def test_missing_recording_not_created(self):
        import sqlite3
        with self.assertRaises(sqlite3.OperationalError):
            self.simulate()
        self.assertFalse(self.path.exists())
