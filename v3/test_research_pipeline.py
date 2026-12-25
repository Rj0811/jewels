import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

from api import handler
from automation import plan as automation_plan
from automation_config import load
from journal import Journal
from research_pipeline import KINDS, run, read_status, report_path, validate_config
from test_strategy_allocation import record, TREND, SWEEP, plan as allocation_plan
from test_shadow_filter import plan as shadow_plan
from test_portfolio_risk import plan as portfolio_plan
from test_signal_quality import book


def config():
    return dict(interval_seconds=300,window_step_seconds=300,lookback_seconds=300,lag_seconds=60,
                train_seconds=100,test_seconds=100,horizon=6,max_gap=2,cost_points=.5,
                min_valid_candidates=4,min_scored_candidates=3,min_book_span_fraction=.8,
                min_evidence_folds=2,max_attempts=2,max_snapshot_bytes=1024*1024,
                plans={"quality-validation":dict(min_complete=1,max_censor_rate=.2),
                       "shadow-filter":shadow_plan(),"strategy-allocation":allocation_plan(),
                       "portfolio-risk":portfolio_plan()})


def populate(db,start):
    with Journal(db) as j:
        book(j,start+1,99,100)
        for dt,model,win in [(12,TREND,False),(30,SWEEP,True),(65,SWEEP,True),
                             (112,TREND,True),(130,SWEEP,False),(165,SWEEP,True),
                             (212,TREND,False),(230,SWEEP,True),(265,SWEEP,True)]:
            record(j,start+dt,model,win)
        book(j,start+299,99,100)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.db=self.root/"recording.sqlite"
        self.work=self.root/"work"
        self.c=dict(symbol="X",configuration_id="a"*64,work_dir=self.work,
                    recording=dict(db=self.db),research_pipeline=config())
        with Journal(self.db):pass

    def test_wait_no_copy_and_disabled(self):
        with patch("research_pipeline.study") as study:
            r=run(self.c,7600)
        self.assertEqual(r["status"],"waiting");study.assert_not_called()
        s=read_status(self.work,"X","a"*64,now=7600)
        self.assertEqual(s["freshness"],"missing")
        self.assertEqual(s["attempt"],0)
        self.assertEqual(run(dict(self.c,research_pipeline=None),7600)["status"],"not_configured")
        self.assertFalse(any((self.work/"candidate-research").glob("run-*")))

    def test_publish_all_same_prefix_history_and_idempotence(self):
        populate(self.db,7200)
        before=self.db.read_bytes()
        result=run(self.c,7600)
        self.assertEqual(result["status"],"complete",result)
        self.assertEqual(self.db.read_bytes(),before)
        s=read_status(self.work,"X","a"*64,now=7600)
        self.assertEqual(s["freshness"],"current")
        latest=s["latest"];self.assertEqual(set(latest["reports"]),set(KINDS))
        for k in KINDS:
            p=report_path(self.work,"X","a"*64,k)
            r=json.loads(p.read_text());self.assertEqual(r["through_seq"],latest["snapshot"]["through_seq"])
            self.assertFalse(r["execution_enabled"])
        self.assertFalse((self.work/"candidate-research"/result["run_id"]/"snapshot.sqlite").exists())
        self.assertEqual(run(self.c,7601)["status"],"already_complete")
        self.assertEqual(read_status(self.work,"X","a"*64,now=9000)["freshness"],"stale")
        self.assertIsNone(report_path(self.work,"X","b"*64,"portfolio-risk"))
        populate(self.db,7500)
        self.assertEqual(run(self.c,7900)["status"],"complete")
        self.assertEqual(len(read_status(self.work,"X","a"*64,now=7900)["history"]),2)
        self.assertEqual(run(self.c,7600)["status"],"clock_regressed")

    def test_retry_failure_preserves_prior_batch_and_limits(self):
        populate(self.db,7200);self.assertEqual(run(self.c,7600)["status"],"complete")
        prior=report_path(self.work,"X","a"*64,"shadow-filter")
        populate(self.db,7500)
        with patch("research_pipeline.study",side_effect=ValueError("synthetic")) as bad:
            self.assertEqual(run(self.c,7900)["status"],"failed")
            self.assertEqual(run(self.c,7901)["status"],"failed")
            self.assertEqual(run(self.c,7902)["status"],"retry_limit")
            self.assertEqual(bad.call_count,2)
        self.assertEqual(report_path(self.work,"X","a"*64,"shadow-filter"),prior)
        s=read_status(self.work,"X","a"*64,now=7902)
        self.assertTrue(s["retry_exhausted"]);self.assertEqual(len(s["history"]),1)
        populate(self.db,7800)
        self.assertEqual(run(self.c,8200)["status"],"complete")

    def test_tamper_rebuild_and_manual_reports_untouched(self):
        populate(self.db,7200);self.assertEqual(run(self.c,7600)["status"],"complete")
        p=report_path(self.work,"X","a"*64,"portfolio-risk")
        manual=self.work/"portfolio-risk.json";manual.write_text("manual")
        p.write_text("{}")
        self.assertIsNone(report_path(self.work,"X","a"*64,"portfolio-risk"))
        self.assertEqual(read_status(self.work,"X","a"*64,now=7600)["freshness"],"unavailable")
        self.assertEqual(run(self.c,7601)["status"],"complete")
        self.assertEqual(manual.read_text(),"manual")
        self.assertEqual(p.read_text(),"{}")
        self.assertNotEqual(report_path(self.work,"X","a"*64,"portfolio-risk"),p)

    def test_config_schedule_and_api_auto_resolution(self):
        populate(self.db,7200)
        path=self.root/"automation.json"
        raw=dict(symbol="X",work_dir="work",recording=dict(db="recording.sqlite",tick=1,target=10,stop=4,
                 historical_bootstrap=False),research_pipeline=config())
        path.write_text(json.dumps(raw));c=load(path)
        self.assertEqual(automation_plan(c)["jobs"]["research_pipeline"],300)
        self.assertEqual(run(c,7600)["status"],"complete")
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.db,"X",production_dir=self.work,configuration_id=c["configuration_id"]))
        th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
        try:
            url=f"http://127.0.0.1:{server.server_port}"
            with urlopen(url+"/research-pipeline") as f:self.assertEqual(json.load(f)["status"],"complete")
            for k in KINDS:
                with urlopen(url+"/"+k+"?file=ignored") as f:self.assertEqual(json.load(f)["status"],"ready")
            with urlopen(url) as f:self.assertIn(b'id="pipelineStudies"',f.read())
        finally:server.shutdown();server.server_close();th.join()

    def test_invalid_limits_and_snapshot_block(self):
        for changes in (dict(interval_seconds=1),dict(min_scored_candidates=100),dict(lag_seconds=10),
                        dict(max_attempts=6),dict(max_snapshot_bytes=100)):
            with self.assertRaises(ValueError):validate_config(dict(config(),**changes))
        populate(self.db,7200)
        with patch("research_pipeline.shutil.disk_usage") as disk:
            disk.return_value.free=0
            self.assertEqual(run(self.c,7600)["status"],"blocked")
        self.assertIsNone(report_path(self.work,"X","a"*64,"portfolio-risk"))


if __name__=="__main__":unittest.main()
