import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import urlopen

from api import handler
from automation import services
from automation_config import load
from journal import Journal
from release_qualification import CERT,certify,read_certificate,review
from research_runner import write_json
from automation_jobs import report_day


class ReleaseQualificationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.path=self.root/"record.sqlite"
        self.cfg=self.root/"automation.json"
        self.cfg.write_text(json.dumps(dict(symbol="X",work_dir="work",recording=dict(db=self.path.name,tick=1,target=10,stop=4,historical_bootstrap=False),dashboard_port=8765,dashboard_auth="basic")))
        self.c=load(self.cfg)
        self.work=self.c["work_dir"];self.work.mkdir()
        self.now=time.time()
        self.launcher()
        with Journal(self.path):
            pass

    def launcher(self):
        write_json(self.work/"launcher.json",dict(schema_version=1,mode="automation_status",symbol="X",
            checked_at=time.time(),state="running",configuration_id=self.c["configuration_id"],
            services={name:dict(state="running",launches=1,returncode=None) for name in services(self.c)},
            execution_enabled=False,live_probability=None,live_trading_ready=False))

    def test_full_synthetic_certificate_build_and_config_bound(self):
        before=self.path.read_bytes()
        r=certify(self.c)
        self.assertEqual(r["status"],"passed",r)
        self.assertEqual(len(r["stages"]),4)
        self.assertFalse(r["production_verified"])
        self.assertEqual(read_certificate(self.c,time.time())["status"],"passed")
        self.assertEqual(read_certificate(dict(self.c,configuration_id="other"),time.time())["status"],"configuration_mismatch")
        with patch("release_qualification.fingerprint",return_value="other"):
            self.assertEqual(read_certificate(self.c,time.time())["status"],"stale")
        self.assertEqual(read_certificate(self.c,r["checked_at"]+7*86400+1)["status"],"stale")
        r["stages"]["protected_dashboard"]["evidence"]={}
        write_json(self.work/CERT,r)
        self.assertEqual(read_certificate(self.c,time.time())["status"],"invalid")
        self.assertEqual(before,self.path.read_bytes())

    def test_short_fixture_cannot_certify(self):
        with patch("release_qualification.smoke",return_value={}),patch("release_qualification.paper_faults",return_value={}),patch("release_qualification.protected_dashboard",return_value={}),patch("release_qualification.isolated_restore",return_value={}):
            r=certify(self.c,180)
        self.assertEqual(r["status"],"insufficient")
        self.assertFalse(r["live_trading_ready"])

    def test_gate_aggregation_and_no_authority(self):
        now=time.time();day=report_day(now)
        (self.work/"daily").mkdir()
        write_json(self.work/"daily"/(day+".json"),{"configuration_id":self.c["configuration_id"]})
        with patch("release_qualification.read_certificate",return_value={"status":"passed"}), \
             patch("release_qualification.observer_report",return_value={"status":"healthy"}), \
             patch("release_qualification.recovery_report",return_value={"status":"passed","roles":{"recording":{"backup_name":"fixture"}}}), \
             patch("release_qualification.selection"),patch("release_qualification.daily",return_value={"recording":{"status":"observed","coverage_fraction":.95}}):
            r=review(self.c,now,auth_mode="basic")
            self.assertEqual(r["status"],"local_recording_review_eligible",r)
            self.assertFalse(r["execution_enabled"])
            self.assertFalse(r["vm_acceptance_verified"])
            self.assertFalse(r["paper_trading_ready"])
            self.assertEqual(review(self.c,now)["status"],"waiting_for_evidence")
            self.assertEqual(review(self.c,now,auth_mode="local_only")["status"],"blocked")
            with patch("release_qualification.selection",side_effect=FileNotFoundError):
                self.assertEqual(review(self.c,now,auth_mode="basic")["status"],"blocked")
            write_json(self.work/"daily"/(day+".json"),{"configuration_id":"old"})
            self.assertEqual(review(self.c,now,auth_mode="basic")["status"],"waiting_for_evidence")

    def test_missing_reports_and_api_no_mutation(self):
        r=review(self.c,time.time(),auth_mode="basic")
        self.assertEqual(r["status"],"waiting_for_evidence")
        self.assertFalse((self.work/CERT).exists())
        before=self.path.read_bytes()
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.path,"X",production_dir=self.work,release_config=self.c))
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            with urlopen(f"http://127.0.0.1:{server.server_port}/release-readiness?config=ignored") as response:
                r=json.load(response)
            self.assertEqual(r["status"],"blocked") # actual API is unprotected
            self.assertFalse(r["execution_enabled"])
            self.assertEqual(self.path.read_bytes(),before)
        finally:
            server.shutdown();server.server_close();thread.join()

    def test_certificate_failure_never_passes(self):
        with patch("release_qualification.smoke",side_effect=ValueError("fixture failure")),patch("release_qualification.paper_faults",return_value={}),patch("release_qualification.protected_dashboard",return_value={}),patch("release_qualification.isolated_restore",return_value={}):
            r=certify(self.c)
        self.assertEqual(r["status"],"failed")
        self.assertEqual(read_certificate(self.c,time.time())["status"],"failed")
        self.assertFalse(r["execution_enabled"])
