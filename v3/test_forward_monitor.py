import json
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
import sqlite3
from threading import Thread
from urllib.request import urlopen
from http.server import ThreadingHTTPServer
from api import handler
from forward_monitor import run,compare,check_config,read_report,protect_output
from forward_supervisor import forward_report_connection
from qualification import _expected_experiment
from journal import Journal
from runtime import Runtime
from test_paper import ledger,candidate
import test_qualification

def config(**kw):
    return dict(dict(recent_seconds=60,max_book_age_seconds=5,max_trade_age_seconds=30,min_comparison_closed=1,
                     max_expectancy_drop_points=1,max_target_rate_drop=.2),**kw)

def market(j,t):
    j.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)
    j.append("X","book",t,dict(buy=[dict(price=99,size=20)],sell=[dict(price=100,size=20)]),observed_ts=t)

class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"paper.sqlite"
    def test_active_then_stale_and_read_only(self):
        with Journal(self.path) as j:
            r=Runtime(j,"X",1,paper=ledger(j),stop=4,supervised=True)
            r.supervisor.start(100)
            market(j,101)
            r.supervisor.last_book=(101,101)
            r.supervisor.heartbeat(102)
        before=self.path.read_bytes()
        report=run(self.path,"X",config(),now=103)
        self.assertEqual(report["operations"]["status"],"degraded")
        self.assertTrue(report["health"]["streams"]["book"]["fresh"])
        self.assertEqual(report["comparison"]["status"],"not_configured")
        self.assertEqual(report["through_seq"],4)
        report=run(self.path,"X",config(),now=130)
        self.assertEqual(report["operations"]["status"],"blocked")
        self.assertIn("heartbeat_stale",[a["code"] for a in report["alerts"]])
        self.assertFalse(report["execution_enabled"])
        self.assertEqual(before,self.path.read_bytes())
    def test_reset_excludes_old_stream(self):
        with Journal(self.path) as j:
            market(j,100)
            j.append("X","feed_reset",101,{"reason":"feed_interrupted"},observed_ts=101)
        r=run(self.path,"X",config(),now=102)
        self.assertFalse(r["health"]["streams"]["book"]["fresh"])
        self.assertEqual(r["health"]["recent_resets"],1)
    def test_orphan_session_critical(self):
        with Journal(self.path) as j:
            j.append("X","paper_session_status",100,dict(session_id="orphan",state="observing"),observed_ts=100)
        r=run(self.path,"X",config(),now=101)
        self.assertEqual(r["operations"]["status"],"blocked")
        self.assertIn("session_integrity",[a["code"] for a in r["alerts"]])
    def test_pinned_prefix_excludes_active_tail(self):
        with Journal(self.path) as j:
            r=Runtime(j,"X",1,paper=ledger(j),stop=4,supervised=True)
            r.supervisor.start(100);market(j,101);r.supervisor.finish(102)
            r.supervisor.start(200);market(j,201);r.supervisor.last_book=(201,201);r.supervisor.heartbeat(202)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            full=forward_report_connection(db,"X",now=203)
            prefix=forward_report_connection(db,"X",now=203,through_seq=full["sessions"][0]["end_seq"])
        self.assertEqual(len(full["sessions"]),2)
        self.assertEqual(len(prefix["sessions"]),1)
        self.assertEqual(prefix["supervisor"]["status"],"stopped")
        self.assertEqual(prefix["audit"]["last_observed"],102)
    def test_saved_report_endpoint_and_stale(self):
        with Journal(self.path) as j: market(j,100)
        r=run(self.path,"X",config(),now=101)
        p=self.path.with_name("monitor.json");p.write_text(json.dumps(r))
        self.assertTrue(read_report(p,"X",now=300)["report_stale"])
        self.assertEqual(read_report(p,"Y",now=102)["status"],"unavailable")
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.path,"X",operations_path=p))
        t=Thread(target=server.serve_forever,daemon=True);t.start()
        try:
            with urlopen(f"http://127.0.0.1:{server.server_port}/operations?file=ignored") as response:
                data=json.load(response)
            self.assertEqual(data["status"],"loaded")
            self.assertFalse(data["execution_enabled"])
        finally:
            server.shutdown();server.server_close();t.join()
    def test_config_and_protection(self):
        with self.assertRaises(ValueError):check_config(config(max_book_age_seconds=6))
        with self.assertRaises(ValueError):protect_output(str(self.path)+"-wal",[self.path],None)
        with self.assertRaises(ValueError):protect_output(self.path,[self.path],None)
    def test_real_bundle_integration_no_sample(self):
        f=test_qualification.QualificationTests();f.setUp()
        try:
            f.bundle()
            with Journal(self.path) as j:market(j,300)
            r=run(self.path,"X",config(),bundle=f.out,criteria=test_qualification.criteria(),recording_db=f.db,now=301)
            self.assertIsNotNone(r["qualification"])
            self.assertFalse(r["qualification"]["qualification_passed"])
            self.assertEqual(r["comparison"]["status"],"insufficient")
            self.assertIsNotNone(r["recording_preflight"])
        finally:
            f.doCleanups()

def fixtures():
    f=test_qualification.QualificationTests();f.setUp();s=f.settings;f.doCleanups()
    row=dict(candidate_id="x",exit_ts=210,net_points=4,net=4,reason="target")
    reports=dict(audit=dict(basic_quality_check=True,last_observed=220),paper=dict(eligible=True,validation=dict(
        validation_complete=True,sample_minimum_met=True,halt=None,open_position=None,pending_unfilled=False,closed_positions=[row])))
    prefix=dict(through_seq=20,sessions=[dict(started_at=300,experiment_id=_expected_experiment(s),clean_end=True,
                recovered_open_position=False,prior_session_unclosed=False)],open_position=None,supervisor=dict(status="stopped"),
                session_integrity_issues=[],paper_events_outside_confirmed_sessions=0,audit=dict(sqlite_ok=True,counts=dict(book=10,trade=10),issues={}),
                qualification_metrics=dict(closed_trades=1,mean_net_points=1,target_rate=0,exits_on_unobserved_days=0))
    return dict(settings=s),reports,prefix

class ComparisonTests(unittest.TestCase):
    def test_degradation_comparable_only(self):
        m,reports,prefix=fixtures()
        r=compare(m,reports,prefix,config())
        self.assertEqual(r["status"],"degradation_alert")
        self.assertEqual(len(r["alerts"]),2)
        prefix["sessions"][0]["experiment_id"]="different"
        r=compare(m,reports,prefix,config())
        self.assertEqual(r["status"],"incompatible")
        self.assertIsNone(r["changes"])
        self.assertEqual(r["alerts"],[])
    def test_insufficient_no_false_alert(self):
        m,reports,prefix=fixtures()
        self.assertEqual(compare(m,reports,prefix,config(min_comparison_closed=2))["status"],"insufficient")
        self.assertEqual(compare(m,reports,None,config())["status"],"insufficient")
        reports["paper"]["validation"]["pending_unfilled"]=True
        self.assertEqual(compare(m,reports,prefix,config())["status"],"insufficient")
    def test_overlap_rejected(self):
        m,reports,prefix=fixtures()
        prefix["sessions"][0]["started_at"]=220
        self.assertEqual(compare(m,reports,prefix,config())["status"],"incompatible")

if __name__=="__main__":
    unittest.main()
