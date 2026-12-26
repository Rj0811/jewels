import copy
import json
import shutil
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

import adaptive_shadow as shadow
import strategy_governance as gov
from adaptive_qualification import BASELINE, digest
from api import handler
from journal import Journal
from opportunity_review import PURGE_SECONDS
# Reuse fixture helpers without importing its TestCase into discovery.
import test_adaptive_shadow as fixtures


class GovernanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = fixtures.AdaptiveShadowTests()
        cls.fixture.setUp()
        cls.addClassCleanup(cls.fixture.doCleanups)
        report=cls.fixture.full_campaign(True)
        assert report["status"]==shadow.PASS
        cls.fixture.j.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.db=self.root/"recording.sqlite"
        shutil.copyfile(self.fixture.db,self.db)
        self.j=Journal(self.db)
        self.addCleanup(self.j.close)
        self.c=dict(symbol="X",work_dir=self.root,recording=dict(db=self.db,tick=.1,cost_points=0))
        w=json.loads((self.fixture.root/shadow.STATE_FILE).read_text())
        w["contract"]["source"]=str(self.db.resolve())
        w["campaign_id"]=digest(w["contract"])
        self.campaign=w["campaign_id"]
        (self.root/shadow.STATE_FILE).write_text(json.dumps(w))
        self.ts=w["contract"]["end"]+1
        self.add("quote",self.ts,dict(bid=99.9,ask=100))
        self.path=self.root/gov.STATE_FILE

    def add(self,kind,t,p):
        self.j.append("X",kind,t,p,observed_ts=t)

    def approve(self):
        return gov.approve(self.c,self.campaign,"Reviewed prospective results",now=self.ts)

    def fresh(self,t):
        minute=int(t//60)*60
        self.add("structure_scan",minute,self.fixture.scan_payload(minute))
        self.add("quote",t,dict(bid=99.9,ask=100))

    def new_window_data(self,reverse=False,full=False):
        base=int(self.ts//60)*60
        opportunities={day*1440+1+j*62:j<11 for day in range(3) for j in range(20)}
        records=[]
        for minute in range(1,(11 if full else 3)*1440):
            t=base+minute*60
            if minute in opportunities:
                raid=opportunities[minute]
                records.append(("structure_candidate",t,t,json.dumps(self.fixture.candidate_payload(t,raid))))
            records.append(("structure_scan",t,t,json.dumps(self.fixture.scan_payload(t))))
            if minute in opportunities:
                records.append(("quote",t+1,t+1,json.dumps(dict(bid=99.9,ask=100))))
                price=110 if opportunities[minute]!=reverse else 96
                records.append(("quote",t+2,t+2,json.dumps(dict(bid=price,ask=price+.1))))
        with self.j.db:
            self.j.db.executemany("INSERT INTO events(symbol,kind,exchange_ts,observed_ts,payload) VALUES('X',?,?,?,?)",records)
        checked=self.ts+(shadow.DURATION if full else 3*86400)
        self.fresh(checked)
        return checked

    def test_explicit_approval_freshness_and_no_execution(self):
        self.assertEqual(gov.read_report(self.root,"X")["effective_research_policy"],BASELINE)
        with self.assertRaisesRegex(ValueError,"reason"):
            gov.approve(self.c,self.campaign," ",now=self.ts)
        with self.assertRaisesRegex(ValueError,"has not passed"):
            gov.approve(self.c,"wrong","review",now=self.ts)
        r=self.approve()
        self.assertEqual(r["status"],"active")
        self.assertEqual(r["effective_research_policy"],"raid_reversal_only")
        self.assertFalse(r["execution_enabled"])
        self.assertFalse(r["automatic_promotion"])
        self.assertIsNone(r["live_probability"])
        self.assertEqual(r["monitor"]["counts"]["total_candidates"],0)
        self.assertEqual(r["monitor"]["start"],self.ts)
        self.assertEqual(gov.read_report(self.root,"X",now=self.ts+181)["effective_research_policy"],BASELINE)
        self.assertEqual(gov.read_report(self.root,"X",now=self.ts+181)["status"],"active")

    def test_approval_rejects_stale_evidence_or_quote(self):
        with self.assertRaisesRegex(ValueError,"fresh recorded quote"):
            gov.approve(self.c,self.campaign,"review",now=self.ts+901)
        with self.assertRaisesRegex(ValueError,"stale"):
            gov.approve(self.c,self.campaign,"review",now=self.ts+gov.APPROVAL_MAX_AGE)
        self.assertFalse(self.path.exists())

    def test_rejected_shadow_not_approvable(self):
        p=self.root/shadow.STATE_FILE
        w=json.loads(p.read_text());w["eligible_scan_count"]=0
        p.write_text(json.dumps(w))
        with self.assertRaisesRegex(ValueError,"has not passed"):
            self.approve()

    def test_pending_then_matured_outcome(self):
        self.approve()
        t=int(self.ts//60)*60+60
        self.add("structure_candidate",t,self.fixture.candidate_payload(t))
        self.add("structure_scan",t,self.fixture.scan_payload(t))
        self.add("quote",t+1,dict(bid=99.9,ask=100))
        self.add("quote",t+2,dict(bid=110,ask=110.1))
        r=gov.monitor(self.c,now=t+2)
        self.assertEqual(r["monitor"]["outcomes"],{"pending":1})
        self.assertEqual(r["status"],"active")
        checked=t+PURGE_SECONDS
        self.fresh(checked)
        r=gov.monitor(self.c,now=checked)
        self.assertEqual(r["monitor"]["outcomes"],{"target":1})
        self.assertEqual(r["status"],"active")

    def test_stale_source_suspends_and_never_auto_reactivates(self):
        r=self.approve()
        r=gov.monitor(self.c,now=self.ts+901)
        self.assertEqual(r["status"],"suspended")
        self.assertIn("quote_stream_stale_or_invalid",r["suspension_reasons"])
        self.assertEqual(r["effective_research_policy"],BASELINE)
        self.fresh(self.ts+1801)
        self.assertEqual(gov.monitor(self.c,now=self.ts+1801)["status"],"suspended")
        with self.assertRaisesRegex(ValueError,"exact current"):
            gov.rollback(self.c,"wrong","review",now=self.ts+1802)
        with self.assertRaisesRegex(ValueError,"rollback current"):
            self.approve()
        r=gov.rollback(self.c,r["version_id"],"Review completed",now=self.ts+1802)
        self.assertEqual(r["status"],"baseline")
        self.assertEqual([x["kind"] for x in r["history"]],["approved","suspended","rolled_back"])
        with self.assertRaisesRegex(ValueError,"already approved"):
            gov.approve(self.c,self.campaign,"review",now=self.ts+1803)

    def test_changed_source_checkpoint_suspends(self):
        r=self.approve()
        with self.j.db:
            self.j.db.execute("UPDATE events SET payload='{}' WHERE seq=?",(r["monitor"]["start_seq"],))
        r=gov.monitor(self.c,now=self.ts+1)
        self.assertEqual(r["status"],"suspended")
        self.assertEqual(r["suspension_reasons"],["source_unavailable_or_integrity_failure"])

    def test_changed_cost_suspends(self):
        self.approve()
        c=copy.deepcopy(self.c);c["recording"]["cost_points"]=.1
        r=gov.monitor(c,now=self.ts+1)
        self.assertEqual(r["suspension_reasons"],["source_settings_changed"])

    def test_early_deterioration(self):
        self.approve()
        checked=self.new_window_data(reverse=True)
        r=gov.monitor(self.c,now=checked)
        self.assertEqual(r["status"],"suspended")
        self.assertIn("negative_stressed_expectancy",r["suspension_reasons"])
        self.assertIn("negative_paired_improvement",r["suspension_reasons"])
        self.assertFalse(r["monitor"]["finalized"])

    def test_passed_window_starts_new_nonoverlapping_window(self):
        a=self.approve()
        checked=self.new_window_data(full=True)
        r=gov.monitor(self.c,now=checked)
        self.assertEqual(r["status"],"active")
        self.assertEqual(r["version_id"],a["version_id"])
        self.assertEqual(r["passed_windows"],1)
        self.assertEqual(r["monitor"]["start"],checked)
        self.assertEqual(r["monitor"]["counts"]["total_candidates"],0)
        self.assertEqual(r["history"][-1]["kind"],"window_passed")
        self.assertEqual(gov.monitor(self.c,now=checked),r)

    def test_final_insufficient_sample_suspends(self):
        self.approve()
        self.fresh(self.ts+shadow.DURATION)
        r=gov.monitor(self.c,now=self.ts+shadow.DURATION)
        self.assertEqual(r["status"],"suspended")
        self.assertIn("completed_window_rejected",r["suspension_reasons"])

    def test_active_rollback_no_source_and_hash_tampering(self):
        r=self.approve()
        r=gov.rollback(self.c,r["version_id"],"Manual rollback",now=self.ts+1)
        self.assertEqual(r["status"],"baseline")
        w=json.loads(self.path.read_text())
        w["events"][0]["detail"]["reason"]="altered"
        self.path.write_text(json.dumps(w))
        self.assertEqual(gov.read_report(self.root,"X")["status"],"unavailable")

    def test_api_read_only(self):
        self.approve()
        before=self.path.read_bytes()
        with ThreadingHTTPServer(("127.0.0.1",0),handler(self.db,"X",production_dir=self.root)) as server:
            t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/strategy-governance") as response:
                    r=json.load(response)
                self.assertEqual(r["status"],"active")
                self.assertFalse(r["execution_enabled"])
                self.assertNotIn("source",r)
            finally:
                server.shutdown();t.join()
        self.assertEqual(self.path.read_bytes(),before)
