import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from contextlib import closing
from automation import Child,plan,services,notify_telegram,telegram_credentials,journal_available
from automation_config import load
from automation_jobs import backup_one,run_daily,run_research,run_backup
from journal import Journal
from test_paper_replay import config as paper_config

class AutomationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);self.path=self.root/"recording.sqlite";self.cfg=self.root/"automation.json"
        self.account=self.root/"account.json";self.account.write_text(json.dumps(paper_config()))
        self.data=dict(symbol="X",work_dir="operations",recording=dict(db="recording.sqlite",tick=1,target=10,stop=4,cost_points=.1,historical_bootstrap=False))
        with Journal(self.path) as j:
            j.append("X","trade",100,dict(price=100,size=1,side="buy"),observed_ts=100)
            j.append("X","book",100,dict(buy=[dict(price=99,size=1)],sell=[dict(price=100,size=1)]),observed_ts=100)
    def load(self):
        self.cfg.write_text(json.dumps(self.data));return load(self.cfg)
    def test_default_plan_no_paper_or_credentials(self):
        c=self.load();p=plan(c)
        self.assertFalse(p["paper_enabled"]);self.assertFalse(p["execution_enabled"])
        self.assertNotIn("--paper-config",p["services"]["recording"])
        self.assertFalse(c["work_dir"].exists())
    def test_paper_acceptance_opt_in(self):
        self.assertIsNone(plan(self.load())["jobs"]["paper_acceptance"])
        self.data["paper_acceptance"]={"interval_seconds":86400}
        p=plan(self.load())
        self.assertEqual(p["jobs"]["paper_acceptance"],86400)
        self.assertFalse(p["paper_enabled"])
        self.data["paper_acceptance"]["interval_seconds"]=10
        with self.assertRaises(ValueError):self.load()
    def test_separate_paper_plan_and_invalid_inputs(self):
        self.data["paper"]=dict(db="paper.sqlite",tick=1,target=10,stop=4,config="account.json",historical_bootstrap=False)
        p=plan(self.load());self.assertIn("--paper-config",p["services"]["paper"])
        self.data["paper"]["db"]="recording.sqlite"
        with self.assertRaises(ValueError):self.load()
        del self.data["paper"]
        self.data["recording"]["live_execution"]=True
        with self.assertRaises(ValueError):self.load()
    def test_reserved_workdir(self):
        self.data["work_dir"]="."
        with self.assertRaises(ValueError):self.load()
    def test_backup_verification_and_scoped_retention(self):
        dest=self.root/"backups";dest.mkdir()
        unrelated=dest/"keep.txt";unrelated.write_text("untouched")
        before=self.path.read_bytes()
        a=backup_one(self.path,dest,"X",1,now=1000000000)
        b=backup_one(self.path,dest,"X",1,now=1000000001)
        self.assertFalse((dest/a["name"]).exists())
        self.assertTrue((dest/b["name"]).exists());self.assertTrue(unrelated.exists())
        with closing(sqlite3.connect(dest/b["name"]/"journal.sqlite")) as db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0],"ok")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0],2)
        self.assertEqual(before,self.path.read_bytes())
    def test_backup_retains_unverified_and_source(self):
        dest=self.root/"backups";dest.mkdir()
        d=dest/"backup-1000000000-abcdefabcdef";d.mkdir();(d/"manifest.json").write_text("{}")
        backup_one(self.path,dest,"X",1,now=1000000001)
        self.assertTrue(d.exists())
        with self.assertRaises(ValueError):backup_one(self.path,self.root,"X",1)
    def test_daily_missing_forward_not_zero_and_immutable(self):
        c=self.load();r=run_daily(c,now=172800)
        data=json.loads(Path(r["output"]).read_text())
        self.assertIsNone(data["forward_day"]);self.assertEqual(data["utc_day"],"1970-01-02")
        self.assertEqual(data["configuration_id"],c["configuration_id"])
        self.assertEqual(run_daily(c,now=172800)["status"],"already_exists")
        self.assertEqual(data["recording_reliability"]["start"],86400)
        self.assertEqual(data["recording_reliability"]["status"],"no_continuous_evidence")
        self.assertIsNone(data["forward_reliability"])
    def test_daily_uses_exact_day_and_pinned_forward_prefix(self):
        from runtime import Runtime
        from test_paper import ledger
        paper=self.root/"paper.sqlite"
        self.data["paper"]=dict(db="paper.sqlite",tick=1,target=10,stop=4,config="account.json",historical_bootstrap=False)
        with Journal(paper) as j:
            r=Runtime(j,"X",1,paper=ledger(j),stop=4,supervised=True)
            s=r.supervisor;s.start(86400)
            for t in range(86400,86411):
                j.append("X","book",t,dict(buy=[dict(price=99,size=1)],sell=[dict(price=100,size=1)]),observed_ts=t)
                j.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)
                s.last_book=(t,t);s.heartbeat(t)
            s.finish(86412)
        c=self.load()
        result=run_daily(c,now=172800)
        data=json.loads(Path(result["output"]).read_text())
        self.assertEqual(data["forward_day"]["book_observations"],11)
        self.assertEqual(data["forward_reliability"]["observed_coverage"]["covered_seconds"],10)
        self.assertEqual(data["forward_status"],"stopped")
        self.assertEqual(data["forward_reliability"]["end"],172800)

    def test_research_waits_without_coverage(self):
        self.data["research"]=dict(interval_seconds=3600,lookback_seconds=360,lag_seconds=60,train_seconds=120,test_seconds=120,horizon=10,max_gap=5,cost_points=.1,target=10,stop=4,config="account.json",min_samples=1,min_closed=1,calibration_min_folds=1)
        c=self.load();c["work_dir"].mkdir()
        r=run_research(c,now=1000)
        self.assertEqual(r["status"],"waiting_for_coverage")
        self.assertTrue((c["work_dir"]/"readiness.json").exists())
        self.assertEqual(list((c["work_dir"]/"research").iterdir()),[])
    def test_child_paper_no_restart_and_service_backoff(self):
        root=self.root/"operations";root.mkdir();(root/"logs").mkdir()
        import sys
        cmd=[sys.executable,"-c","print('synthetic child')"]
        paper=Child("paper",cmd,0);paper.step(root,0)
        paper.process.wait(timeout=5);paper.step(root,1)
        self.assertEqual(paper.state,"stopped");paper.step(root,999);self.assertEqual(paper.launches,1)
        service=Child("recording",cmd,1);service.step(root,0)
        service.process.wait(timeout=5);service.step(root,1)
        self.assertEqual(service.state,"backoff");service.step(root,2);self.assertEqual(service.launches,1)
        service.step(root,6);service.process.wait(timeout=5);service.step(root,7)
        self.assertEqual(service.launches,2);self.assertEqual(service.state,"stopped")
    def test_job_startup_waits_for_journal_and_preserves_recording_backup(self):
        self.assertTrue(journal_available(self.path))
        self.assertFalse(journal_available(self.root/"missing.sqlite"))
        self.data["paper"]=dict(db="missing.sqlite",tick=1,target=10,stop=4,config="account.json",historical_bootstrap=False)
        self.data["backup"]=dict(interval_seconds=300,retain=1)
        c=self.load()
        r=run_backup(c)
        self.assertEqual(r["recording"]["event_count"],2)
        self.assertEqual(r["paper"]["status"],"backup_error")
        day=run_daily(c,now=172800)
        self.assertEqual(json.loads(Path(day["output"]).read_text())["forward_status"],"journal_unavailable")
    def test_configuration_id_changes_with_account_input(self):
        self.data["paper"]=dict(db="paper.sqlite",tick=1,target=10,stop=4,config="account.json",historical_bootstrap=False)
        ident=self.load()["configuration_id"]
        d=paper_config();d["equity"]+=100
        self.account.write_text(json.dumps(d))
        self.assertNotEqual(ident,self.load()["configuration_id"])
    def test_telegram_only_alert_codes_and_no_exception_leak(self):
        class Reply:
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,n):return b'{"ok":true}'
        def opener(req,timeout):
            self.assertEqual(timeout,5)
            payload=json.loads(req.data);self.assertEqual(payload["chat_id"],"123")
            self.assertNotIn("secret",payload["text"]);self.assertIn("heartbeat_stale",payload["text"])
            return Reply()
        self.assertTrue(notify_telegram(("1:secret","123"),"X",[("heartbeat_stale","critical")],opener=opener))
        def fail(*a,**kw):raise OSError("1:secret")
        self.assertFalse(notify_telegram(("1:secret","123"),"X",[],opener=fail))
        with patch.dict(os.environ,{},clear=True):
            with self.assertRaises(ValueError):telegram_credentials()

if __name__=="__main__":
    unittest.main()
