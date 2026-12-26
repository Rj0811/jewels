import json
import tempfile
import threading
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import urlopen
from unittest.mock import patch

import adaptive_qualification as qual
import adaptive_shadow as shadow
import opportunity_review as review
import research_lifecycle as lifecycle
import strategy_governance as governance
from automation import plan
from automation_config import load
from api import handler
from journal import Journal
from test_adaptive_qualification import fixture
import test_strategy_governance as governance_fixtures


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);self.db=self.root/"recording.sqlite";self.config=self.root/"automation.json"
        self.data=dict(symbol="X",work_dir="ops",recording=dict(db="recording.sqlite",tick=.1,target=10,stop=4,historical_bootstrap=False))
        self.data["research_lifecycle"]={"enabled":True}
        self.c=self.load()
        self.work=self.c["work_dir"];self.work.mkdir()
        (self.work/"launcher.json").write_text(json.dumps(dict(mode="automation_status",symbol="X",configuration_id=self.c["configuration_id"])))
        self.j=Journal(self.db);self.addCleanup(self.j.close)
        self.now=review.midnight("2026-12-28")+60
        self.lo,self.cut,self.hi=map(review.midnight,lifecycle.window(self.now))

    def load(self):
        self.config.write_text(json.dumps(self.data));return load(self.config)

    def add(self,kind,t,p):
        self.j.append("X",kind,t,p,observed_ts=t)

    def seed_source(self):
        # Source sequence exists and spans the full planned period.
        for i in range(280):
            self.add("quote",self.lo-300+i,dict(bid=99.9,ask=100))
        self.add("quote",self.hi,dict(bid=99.9,ask=100))

    def qualified(self):
        return fixture("2026-12-14",days=7)

    def test_opt_in_plan_and_strict_config(self):
        p=plan(self.c)
        self.assertIn("research_lifecycle",p["services"])
        self.assertIn("--expected-config-id",p["services"]["research_lifecycle"])
        self.assertEqual(p["jobs"]["research_lifecycle"],3600)
        self.assertFalse(p["paper_enabled"])
        self.data["research_lifecycle"]=None
        self.assertNotIn("research_lifecycle",plan(self.load())["services"])
        self.data["research_lifecycle"]={"enabled":False}
        with self.assertRaises(ValueError):self.load()

    def test_fixed_week_and_no_source_waits(self):
        self.assertEqual(lifecycle.window(self.now),("2026-12-14","2026-12-21","2026-12-28"))
        self.assertEqual(lifecycle.window(self.now+6*86400),lifecycle.window(self.now))
        self.assertEqual(lifecycle.historical_review(self.c,self.now)["status"],"waiting_for_full_calendar_span")
        self.assertFalse((self.work/qual.REPORT_FILE).exists())

    def test_real_empty_review_does_not_qualify(self):
        self.seed_source()
        r=lifecycle.historical_review(self.c,self.now)
        self.assertEqual(r["status"],"waiting_for_recorded_decisions")
        self.assertFalse((self.work/qual.REPORT_FILE).exists())

    def test_qualification_to_shadow_auto_start_no_approval(self):
        self.seed_source()
        source=self.qualified()
        with patch("research_lifecycle.review.review",return_value=source) as mock:
            r=lifecycle.historical_review(self.c,self.now)
            self.assertEqual(r["status"],"eligible_for_prospective_shadow_review")
            self.assertEqual(mock.call_count,1)
            self.assertEqual(lifecycle.historical_review(self.c,self.now)["status"],"qualification_waiting_for_shadow")
            self.assertEqual(mock.call_count,1)
        r=lifecycle.tick(self.c,now=self.now)
        self.assertEqual(r["action"],"shadow_started")
        self.assertEqual(r["shadow_status"],"collecting")
        self.assertEqual(r["governance_status"],"not_started")
        self.assertFalse((self.work/governance.STATE_FILE).exists())
        r=lifecycle.tick(self.c,now=self.now+60)
        self.assertEqual(r["action"],"shadow_updated")
        self.assertFalse(r["execution_enabled"])
        self.assertEqual(lifecycle.historical_review(self.c,self.now+60)["status"],"shadow_collecting")

    def test_stale_quote_defers_shadow(self):
        self.seed_source();qual.publish(self.qualified(),"X",self.work)
        r=lifecycle.tick(self.c,now=self.now+901)
        self.assertEqual(r["action"],"waiting_for_fresh_quote")
        self.assertFalse((self.work/shadow.STATE_FILE).exists())

    def test_reserved_manual_holdout_not_reused(self):
        self.seed_source()
        qual.publish(fixture("2026-12-15",days=6,holdout_reversal=True),"X",self.work)
        with patch("research_lifecycle.review.review") as scan:
            self.assertEqual(lifecycle.historical_review(self.c,self.now)["status"],"holdout_reserved")
            scan.assert_not_called()

    def test_same_week_cannot_repeat_rejected_test(self):
        self.seed_source()
        with patch("research_lifecycle.review.review",return_value=fixture("2026-12-14",days=7,holdout_reversal=True)) as scan:
            self.assertEqual(lifecycle.historical_review(self.c,self.now)["status"],"holdout_rejected")
            self.assertEqual(lifecycle.historical_review(self.c,self.now+86400)["status"],"weekly_window_already_reviewed")
            self.assertEqual(scan.call_count,1)

    def test_regime_shift_minutes_and_immutable_day(self):
        for start,reg in ((self.hi-2*86400,"balanced"),(self.hi-86400,"bearish_trend")):
            for minute in range(130):
                t=start+minute*60
                self.add("intelligence",t,{"facts":{"regime":reg}})
                self.add("intelligence",t+1,{"facts":{"regime":reg}})
        r=lifecycle.daily(self.c,now=self.now)
        self.assertEqual(r["day"],"2026-12-27")
        self.assertTrue(r["regimes"]["dominant_regime_changed"])
        self.assertEqual(r["regimes"]["current"]["known_minutes"],130)
        self.assertIn("dominant_regime_changed",r["alerts"])
        with patch("research_lifecycle.historical_review",side_effect=AssertionError("must not repeat")):
            self.assertEqual(lifecycle.daily(self.c,now=self.now+3600),r)
        self.assertFalse(r["execution_enabled"])

    def test_status_fresh_stale_and_config_mismatch(self):
        r=lifecycle.tick(self.c,now=self.now)
        self.assertEqual(lifecycle.read_report(self.work,"X",self.c["configuration_id"],now=self.now)["status"],r["status"])
        self.assertEqual(lifecycle.read_report(self.work,"X",now=self.now+181)["status"],"stale")
        self.assertEqual(lifecycle.read_report(self.work,"X","other",now=self.now)["status"],"configuration_mismatch")
        path=self.work/lifecycle.REPORT
        data=json.loads(path.read_text());data["execution_enabled"]=True;path.write_text(json.dumps(data))
        self.assertEqual(lifecycle.read_report(self.work,"X",now=self.now)["status"],"unavailable")

    def test_api_get_only(self):
        lifecycle.tick(self.c,now=self.now)
        with ThreadingHTTPServer(("127.0.0.1",0),handler(self.db,"X",production_dir=self.work)) as server:
            t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/research-lifecycle") as response:
                    self.assertFalse(json.load(response)["execution_enabled"])
                with urlopen(f"http://127.0.0.1:{server.server_port}/dashboard.js") as response:
                    self.assertIn(b"/research-lifecycle",response.read())
            finally: server.shutdown();t.join()

    def test_supervised_governance_suspends_no_automatic_approval(self):
        # Reuse prior phase's tested full prospective campaign, and real registry.
        cls=governance_fixtures.GovernanceTests
        cls.setUpClass()
        self.addCleanup(cls.doClassCleanups)
        f=cls();f.setUp();self.addCleanup(f.doCleanups)
        c=f.c|dict(configuration_id="test",research_lifecycle={"enabled":True})
        (f.root/"launcher.json").write_text(json.dumps(dict(mode="automation_status",symbol="X",configuration_id="test")))
        r=lifecycle.tick(c,now=f.ts)
        self.assertEqual(r["action"],"awaiting_manual_approval")
        self.assertFalse((f.root/governance.STATE_FILE).exists())
        approved=f.approve()
        r=lifecycle.tick(c,now=f.ts+1)
        self.assertEqual(r["action"],"governance_monitored")
        self.assertEqual(r["version_id"],approved["version_id"])
        r=lifecycle.tick(c,now=f.ts+901)
        self.assertEqual(r["governance_status"],"suspended")
        self.assertIn("governance_suspended",r["alerts"])
        self.assertEqual(lifecycle.historical_review(c,f.ts+901)["status"],"governance_suspended")

    def test_failed_watch_check_published_without_overwriting_evidence(self):
        self.seed_source();qual.publish(self.qualified(),"X",self.work)
        lifecycle.tick(self.c,now=self.now)
        saved=(self.work/shadow.STATE_FILE).read_bytes()
        with patch("research_lifecycle.shadow.update",side_effect=ValueError("simulated error")):
            r=lifecycle.tick(self.c,now=self.now+60)
        self.assertEqual(r["action"],"check_failed")
        self.assertIn("lifecycle_check_failed",r["alerts"])
        self.assertEqual(saved,(self.work/shadow.STATE_FILE).read_bytes())
        self.assertEqual(lifecycle.tick(self.c,now=self.now+61)["action"],"shadow_updated")
