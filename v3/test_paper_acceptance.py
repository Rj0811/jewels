import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import urlopen

import paper_acceptance as acceptance
from api import handler
from journal import Journal


class PaperAcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report=acceptance.run_suite()

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.path=self.root/acceptance.REPORT

    def save(self,**updates):
        self.path.write_text(json.dumps(self.report|updates))

    def test_full_synthetic_suite(self):
        r=self.report
        self.assertEqual(r["status"],"passed",r["results"])
        self.assertEqual(len(r["results"]),14)
        self.assertFalse(r["execution_enabled"])
        self.assertFalse(r["production_verified"])
        self.assertEqual(r["results"][0]["evidence"]["closed"],24)
        self.assertEqual(r["results"][0]["evidence"]["partial_exits"],8)

    def test_fresh_and_expired_report(self):
        self.assertEqual(acceptance.read_report(self.root)["status"],"not_run")
        self.save()
        now=self.report["checked_at"]
        self.assertEqual(acceptance.read_report(self.root,now)["status"],"passed")
        self.assertEqual(acceptance.read_report(self.root,now+acceptance.MAX_REPORT_AGE+1)["status"],"stale")
        self.assertEqual(acceptance.read_report(self.root,now-1)["status"],"stale")
        self.save(source_sha256="wrong")
        self.assertEqual(acceptance.read_report(self.root,now)["status"],"stale")

    def test_invalid_report_and_nonfinite_evidence(self):
        self.save(execution_enabled=True)
        self.assertEqual(acceptance.read_report(self.root)["status"],"invalid")
        self.save(results=[])
        self.assertEqual(acceptance.read_report(self.root)["status"],"invalid")
        self.save(status="failed")
        self.assertEqual(acceptance.read_report(self.root)["status"],"invalid")
        self.save(extra=float("nan"))
        self.assertEqual(acceptance.read_report(self.root)["status"],"invalid")

    def test_failed_scenario_not_passed(self):
        def fault(path):
            raise RuntimeError("injected test fault")
        with patch.object(acceptance,"SCENARIOS",(fault,)):
            result=acceptance.run_suite()
        self.assertEqual(result["status"],"failed")
        self.assertFalse(result["results"][0]["passed"])
        self.assertFalse(result["execution_enabled"])

    def test_dashboard_uses_configured_report_path(self):
        self.save()
        db=self.root/"recording.sqlite"
        with Journal(db):pass
        before=db.read_bytes()
        http=ThreadingHTTPServer(("127.0.0.1",0),handler(db,"X",production_dir=self.root))
        thread=Thread(target=http.serve_forever,daemon=True)
        thread.start()
        try:
            with urlopen(f"http://127.0.0.1:{http.server_port}/paper-acceptance?file=ignored") as response:
                r=json.load(response)
            self.assertEqual(r["status"],"passed")
            self.assertFalse(r["production_verified"])
            self.assertEqual(db.read_bytes(),before)
        finally:
            http.shutdown();http.server_close();thread.join()
