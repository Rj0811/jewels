import json
import tempfile
import threading
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

import adaptive_shadow as shadow
import depth_research as dr
import execution_readiness as er
import market_context as mc
import position_research as pr
import opportunity_review as review
from api import handler
from journal import Journal
import test_depth_research as fixture


class MarketTests(unittest.TestCase):
    def setUp(self):
        self.j=Journal(":memory:");self.addCleanup(self.j.close)
        self.t=review.midnight("2026-12-26")+600
        self.c=dict(symbol="X",recording=dict(tick=.1))
        self.plan=fixture.plan()

    def add(self,ts,b=99.9,a=100,bs=5,as_=5,age=0):
        self.j.append("X","book",ts-age,fixture.book(b,a,bs,as_),observed_ts=ts)

    def seed(self,*,wide=False,thin=False,aged=False,gap=False,invalid=False):
        for n in range(600):
            if n>=300 and gap and 400<n<420:continue
            current=n>=300
            self.add(self.t-599+n,99.9,100.5 if wide and current else 100,
                1 if thin and current else 5,1 if thin and current else 5,1 if aged and current else 0)
        if invalid:self.j.append("X","feed_reset",self.t,{},observed_ts=self.t)

    def evaluate(self):return er.liquidity(self.j.db,self.c,self.t,self.plan)

    def test_healthy_adjacent_windows(self):
        self.seed();r=self.evaluate()
        self.assertTrue(all(r["gates"].values()),r)
        self.assertEqual(r["current"]["valid_books"],300)
        self.assertEqual(r["current"]["two_sided_full_fraction"],1)

    def test_widened_spread(self):
        self.seed(wide=True);r=self.evaluate()
        self.assertFalse(r["gates"]["spread_not_deteriorated"])
        self.assertTrue(r["gates"]["recent_book_coverage"])

    def test_thin_depth(self):
        self.seed(thin=True);r=self.evaluate()
        self.assertFalse(r["gates"]["current_two_sided_depth"])
        self.assertEqual(r["current"]["two_sided_full_fraction"],0)
        self.assertIsNone(r["gates"]["snapshot_slippage_not_deteriorated"])

    def test_source_clock_age(self):
        # Shift every current source clock by one second without duplicate
        # source times at the comparison window boundary.
        self.seed(aged=True);r=self.evaluate()
        self.assertFalse(r["gates"]["source_age_not_deteriorated"])

    def test_missing_books(self):
        self.seed(gap=True);r=self.evaluate()
        self.assertFalse(r["gates"]["recent_book_coverage"])
        self.assertIsNone(r["gates"]["spread_not_deteriorated"])

    def test_reset_fails_window(self):
        self.seed(invalid=True);r=self.evaluate()
        self.assertFalse(r["gates"]["recent_book_coverage"])
        self.assertEqual(r["current"]["invalid"]["feed_reset"],1)

    def test_quote_only_fails_window(self):
        self.j.append("X","quote",self.t,dict(bid=99.9,ask=100),observed_ts=self.t)
        r=self.evaluate();self.assertEqual(r["current"]["valid_books"],0)
        self.assertFalse(r["gates"]["recent_book_coverage"])

    def test_event_cap_is_not_a_pass(self):
        from unittest.mock import patch
        self.seed()
        with patch.dict(er.PLAN,max_events_per_window=50):
            r=self.evaluate()
        self.assertTrue(r["current"]["overflow"]);self.assertFalse(r["current"]["usable"])

    def test_snapshot_slippage_deterioration(self):
        for n in range(600):
            ts=self.t-599+n
            p=fixture.book(99.9,100)
            if n>=300:
                p["sell"]=[dict(price=100,size=1),dict(price=100.6,size=1)]
            self.j.append("X","book",ts,p,observed_ts=ts)
        r=self.evaluate()
        self.assertTrue(r["gates"]["current_two_sided_depth"])
        self.assertFalse(r["gates"]["snapshot_slippage_not_deteriorated"])

    def test_invalid_grid_counts_in_denominator(self):
        for n in range(600):
            self.add(self.t-599+n,a=100.05 if n>=300 else 100)
        r=self.evaluate()
        self.assertEqual(r["current"]["invalid"]["invalid_book"],300)
        self.assertFalse(r["gates"]["recent_book_coverage"])


class ReportTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.c=dict(symbol="X",work_dir=self.root,configuration_id="config",recording=dict(db=self.root/"events.sqlite",tick=.1,cost_points=0))
        self.t=review.midnight("2026-12-26")

    def test_missing_and_stale_state(self):
        r=er.check(self.c,now=self.t)
        self.assertEqual(r["status"],"waiting_for_depth_review")
        self.assertFalse(r["live_trading_ready"])
        self.assertEqual(er.read_report(self.root,"X","config",now=self.t),r)
        self.assertEqual(er.read_report(self.root,"X","different",now=self.t)["status"],"configuration_mismatch")
        self.assertEqual(er.read_report(self.root,"X","config",now=self.t+181)["status"],"stale")
        with self.assertRaisesRegex(ValueError,"regressed"):er.check(self.c,now=self.t-1)

    def test_corrupt_depth_state_fail_closed(self):
        (self.root/dr.STATE).write_text("{}")
        r=er.check(self.c,now=self.t)
        self.assertEqual(r["status"],"attention")
        self.assertIn("source_or_depth_evidence_unavailable",r["alerts"])
        self.assertFalse(r["paper_execution_ready"])

    def test_report_cannot_authorize_execution(self):
        r=er.check(self.c,now=self.t);r["live_trading_ready"]=True
        (self.root/er.REPORT).write_text(json.dumps(r))
        self.assertEqual(er.read_report(self.root,"X",now=self.t)["status"],"unavailable")

    def test_refuse_output_alias(self):
        self.c["recording"]["db"].write_text("source")
        (self.root/er.REPORT).hardlink_to(self.c["recording"]["db"])
        with self.assertRaisesRegex(ValueError,"unsafe"):er.check(self.c,now=self.t)
        self.assertEqual(self.c["recording"]["db"].read_text(),"source")


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixture.DepthCampaignTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.f=self.fixture.f

    def test_finalized_campaign_recency_context_and_checkpoint(self):
        f=self.f;self.fixture.record_window(f.begin)
        end=f.begin+shadow.DURATION
        self.assertEqual(pr.update(f.c,now=end)["status"],pr.FORWARD_PASS)
        f.add("book",end+1,fixture.book(99.9,100))
        self.assertEqual(dr.run_review(f.c,fixture.plan(),now=end+1)["status"],dr.PASS)
        self.assertEqual(er.check(f.c,now=end+1)["status"],"waiting_for_depth_forward")
        start=dr.start(f.c,now=end+1)["start"]
        r=er.check(f.c,now=start);self.assertEqual(r["status"],"attention")
        self.assertFalse(r["gates"]["recent_pair_sample"])
        self.fixture.record_window(start)
        # Add recent independent opportunities at the end of the fixed
        # campaign; context is generated as part of the synthetic decision.
        for day in (11,12,13):
            for i in range(10):
                t=int(start)//60*60+day*86400+60+i*3720
                p=f.candidate(t);biases={k:"bullish" for k in mc.FRAMES};session=mc.session(t)
                p.update(biases=biases,session_utc=session,market_context=dict(version=mc.VERSION,
                    observed_ts=t,session_utc=session,biases=biases,regime="balanced",volatility="normal",
                    depth_imbalance=0,liquidity="balanced",spread_ticks=1,spread="tight"))
                f.add("structure_candidate",t,p);f.add("structure_scan",t,f.scan(t))
                path=[(1,99.9,100),(2,104,104.1),(3,104,104.1)]
                path+= [(4,100,100.1),(5,100,100.1),(6,96,96.1),(7,96,96.1)] if i<5 else [(4,110,110.1),(5,110,110.1)]
                for offset,b,a in path:f.add("book",t+offset,fixture.book(b,a))
        finish=start+shadow.DURATION
        for n in range(600):f.add("book",finish-599+n,fixture.book(99.9,100))
        self.assertEqual(dr.update(f.c,now=finish)["status"],dr.FORWARD_PASS)
        campaign_bytes=(f.work/dr.STATE).read_bytes()
        # The recorder can append after the watchdog's as-of time.
        later=f.add("book",finish+.1,fixture.book(99.9,100))
        r=er.check(f.c,now=finish)
        self.assertLess(r["observed_source_head"],later)
        self.assertEqual(r["status"],"research_observations_passed",r["gates"])
        self.assertEqual(r["performance"]["recent"]["complete_pairs"],30)
        self.assertEqual(r["performance"]["regimes"]["balanced"]["total"],30)
        frozen=json.loads(campaign_bytes)
        # A campaign with only old signals does not get a recent-performance pass.
        frozen["rows"]=frozen["rows"][:60]
        sparse=er.performance(frozen,.1,finish)
        self.assertEqual(sparse["recent"]["total"],0);self.assertFalse(sparse["gates"]["recent_pair_sample"])
        self.assertIsNone(sparse["gates"]["recent_positive_stressed"])
        # A cohort with many failed entries must alert even without ten complete pairs.
        frozen=json.loads(campaign_bytes)
        for row in frozen["rows"][-30:]:
            for arm in row["depth"].values():
                arm.update(status="entry_unfilled",entry_quantity=0,remaining_quantity=0,entry=None,entry_ts=None,
                    entry_slippage_points=None,exit_slippage_points=None,max_exit_delay_seconds=None,terminal_trigger_ts=None,
                    net_r=None,stressed_r=None,partial_lot_compatible=None,net_points_requested=None)
        degraded=er.performance(frozen,.1,finish)
        self.assertFalse(degraded["gates"]["recent_pair_sample"])
        self.assertFalse(degraded["gates"]["recent_full_entry"])
        self.assertFalse(degraded["gates"]["recent_unresolved"])
        self.assertEqual(er.classify(degraded["gates"],dr.FORWARD_PASS),"attention")
        self.assertFalse(r["execution_enabled"]);self.assertFalse(r["paper_execution_ready"])
        self.assertEqual((f.work/dr.STATE).read_bytes(),campaign_bytes)
        with ThreadingHTTPServer(("127.0.0.1",0),handler(f.db,"X",production_dir=f.work)) as server:
            # API checks the wall clock; fixture campaign ends in the future,
            # so explicitly test the stale response rather than faking time.
            t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/execution-readiness") as res:api=json.load(res)
                self.assertEqual(api["status"],"stale");self.assertFalse(api["live_trading_ready"])
            finally:server.shutdown();t.join()
        # A changed cursor must replace a passing report, not leave it green.
        f.j.db.execute("UPDATE events SET payload='{}' WHERE seq=?",(r["source_cursor"],));f.j.db.commit()
        r=er.check(f.c,now=finish+1)
        self.assertEqual(r["status"],"attention");self.assertEqual(r["alerts"],["source_or_depth_evidence_unavailable"])

    def test_diagnostic_nonpositive_and_unresolved(self):
        d=dict(status="censored",entry_quantity=1,requested_quantity=2,remaining_quantity=1,partial_lot_compatible=True,
            reason="feed_reset",net_r=None,entry_slippage_points=0,exit_slippage_points=None,max_exit_delay_seconds=None)
        policy="half_1r_breakeven"
        r=dict(ts=1,seq=1,quote=dict(model="test",side="BUY",outcomes={policy:dict(status="target",net_r=2)}),
            depth={policy:d,dr.BASELINE:d})
        obs=er.diagnostic(r,policy,"unknown")["observations"]
        self.assertIn("quote_positive_depth_unresolved",obs);self.assertIn("modeled_unresolved_exposure",obs)
        self.assertNotIn("modeled_nonpositive_return",obs)


if __name__=="__main__":unittest.main()
