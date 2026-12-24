from datetime import datetime,timezone
from pathlib import Path
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen
from urllib.error import HTTPError
from unittest.mock import patch

from api import handler
from automation_config import load
from automation_jobs import run_daily
from automation import services
from startup_diagnostics import check
from production_status import read_status
from journal import Journal


class ProductionTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Path(t.name);self.db=self.root/"recording.sqlite";self.work=self.root/"ops"
        self.config=self.root/"automation.json"
        self.now=datetime(2025,1,3,tzinfo=timezone.utc).timestamp()
        self.config.write_text(json.dumps(dict(symbol="X",work_dir="ops",dashboard_port=8765,
            recording=dict(db="recording.sqlite",tick=1,target=10,stop=4,historical_bootstrap=False,cost_points=.1),daily_report=True)))
        self.c=load(self.config)

    def save(self,path,data):
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(data))

    def launcher(self,**updates):
        r=dict(schema_version=1,mode="automation_status",symbol="X",checked_at=self.now-2,
               state="running",configuration_id=self.c["configuration_id"],services={
                   "recording":dict(state="running",launches=1,returncode=None)},
               execution_enabled=False,live_probability=None,live_trading_ready=False)
        r.update(updates);self.save(self.work/"launcher.json",r)

    def report(self):
        return read_status(self.work,"X",now=self.now,configuration_id=self.c["configuration_id"])

    def actual_daily(self):
        with Journal(self.db) as j:
            for t in (self.now-86400,self.now-86398):
                j.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)
                j.append("X","book",t,dict(buy=[dict(price=99,size=1)],sell=[dict(price=100,size=1)]),observed_ts=t)
        return Path(run_daily(self.c,now=self.now)["output"])

    def test_missing_days_not_imputed(self):
        result=self.report()
        self.assertEqual(result["launcher"]["status"],"missing")
        self.assertEqual(len(result["days"]),14)
        self.assertTrue(all(d["status"]=="missing" for d in result["days"]))
        self.assertIsNone(result["totals"])
        self.assertFalse(self.work.exists())
        self.assertFalse(result["execution_enabled"])

    def test_actual_daily_continuity_and_independent_launcher(self):
        path=self.actual_daily();self.launcher()
        before=path.read_bytes()
        r=self.report()
        self.assertEqual(r["launcher"]["status"],"running")
        self.assertEqual(r["days"][0]["recording"]["covered_seconds"],2)
        self.assertIsNone(r["days"][0]["paper"])
        self.assertIsNone(r["totals"])
        self.assertEqual(path.read_bytes(),before)

    def test_stale_mismatch_and_stopped_are_not_running(self):
        self.launcher(checked_at=self.now-40)
        self.assertEqual(self.report()["launcher"]["status"],"stale")
        self.launcher(configuration_id="different")
        self.assertEqual(self.report()["launcher"]["status"],"configuration_mismatch")
        self.launcher(state="stopped",checked_at=self.now-100)
        self.assertEqual(self.report()["launcher"]["status"],"stopped")

    def test_daily_projection_and_invalid_input(self):
        p=self.actual_daily()
        r=json.loads(p.read_text())
        r.update(forward_day=dict(day=r["utc_day"],book_observations=5,closed_trades=2,net_points=-4,net_account_units=-8),
                 provisional=True,forward_status="stopped")
        self.save(p,r)
        self.assertEqual(self.report()["totals"]["reported_days"],1)
        self.assertEqual(self.report()["totals"]["net_points"],-4)
        r["recording_reliability"]["execution_enabled"]=True
        self.save(p,r)
        result=self.report()
        self.assertEqual(result["days"][0]["status"],"unavailable")
        self.assertIsNone(result["totals"])

    def test_nonfinite_future_and_wrong_symbol_reports_rejected(self):
        self.launcher(checked_at=self.now+1)
        self.assertEqual(self.report()["launcher"]["status"],"unavailable")
        self.launcher(symbol="OTHER")
        self.assertEqual(self.report()["launcher"]["status"],"unavailable")
        p=self.actual_daily();r=json.loads(p.read_text())
        r["recording_reliability"]["observed_coverage"]["covered_seconds"]=float("nan")
        self.save(p,r)
        self.assertEqual(self.report()["days"][0]["status"],"unavailable")

    def test_http_fixed_directory_no_query_path_selection(self):
        self.actual_daily();self.launcher(checked_at=self.now)
        remote=self.root/"unrelated";remote.mkdir()
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.db,"X",production_dir=self.work))
        th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
        try:
            with patch("production_status.time.time",return_value=self.now):
                with urlopen(f"http://127.0.0.1:{server.server_port}/production?path={remote}",timeout=3) as response:
                    data=json.load(response)
                    self.assertEqual(data["days"][0]["status"],"loaded")
                    self.assertFalse(data["execution_enabled"])
            with urlopen(f"http://127.0.0.1:{server.server_port}/",timeout=3) as response:
                self.assertIn(b'id="productionTab"',response.read())
        finally:
            server.shutdown();server.server_close();th.join()

    def test_startup_diagnostics_never_create_or_launch(self):
        with patch("startup_diagnostics.importlib.util.find_spec",return_value=object()):
            r=check(self.c)
        self.assertFalse(r["blocked"])
        self.assertFalse(self.db.exists())
        self.assertFalse(self.work.exists())
        self.assertIn("--production-dir",services(self.c)["dashboard"])
        self.work.mkdir();(self.work/"unrelated.txt").write_text("untouched")
        with patch("startup_diagnostics.importlib.util.find_spec",return_value=object()):
            self.assertTrue(check(self.c)["blocked"])

    def test_invalid_existing_journal(self):
        self.db.write_text("not a database")
        with patch("startup_diagnostics.importlib.util.find_spec",return_value=object()):
            r=check(self.c)
        self.assertTrue(r["blocked"])
        self.assertEqual(self.db.read_text(),"not a database")


if __name__=="__main__":
    unittest.main()
