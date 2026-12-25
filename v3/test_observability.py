import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from urllib.request import urlopen
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from api import handler
from automation import services
from automation_config import load
from journal import Journal
from observability import REPORT, check, journal_snapshot, merge_incidents, read_status, sample
from research_runner import write_json


class ObservabilityTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.path=self.root/"record.sqlite"
        self.cfg=self.root/"automation.json"
        self.data=dict(symbol="X",work_dir="work",recording=dict(db=self.path.name,tick=1,target=10,stop=4,historical_bootstrap=False))
        self.cfg.write_text(json.dumps(self.data))
        self.c=load(self.cfg)
        self.work=self.c["work_dir"];self.work.mkdir()
        self.launcher(100)
        with Journal(self.path) as j:
            self.feed(j,100)

    def launcher(self,t,state="running",recording="running"):
        write_json(self.work/"launcher.json",dict(schema_version=1,mode="automation_status",symbol="X",
            checked_at=t,state=state,configuration_id=self.c["configuration_id"],
            services={k:dict(state=v,launches=1,returncode=None) for k,v in (("recording",recording),("observability","running"))},
            execution_enabled=False,live_probability=None,live_trading_ready=False))

    def feed(self,j,t):
        j.append("X","book",t,{},observed_ts=t)
        j.append("X","trade",t,{},observed_ts=t)

    def snap(self,t):
        from collections import namedtuple
        Usage=namedtuple("Usage","total used free")
        with patch("observability.shutil.disk_usage",return_value=Usage(100*1024**3,10*1024**3,90*1024**3)):
            return sample(self.c,now=t)

    def test_default_optional_service(self):
        self.assertIn("observability",services(self.c))
        self.data["observability"]=None
        self.cfg.write_text(json.dumps(self.data))
        self.assertNotIn("observability",services(load(self.cfg)))
        self.data["observability"]={"interval_seconds":1}
        self.cfg.write_text(json.dumps(self.data))
        with self.assertRaises(ValueError):load(self.cfg)

    def test_incident_dedup_and_recovery(self):
        a=self.snap(100)
        self.assertEqual(a["status"],"healthy",a)
        self.launcher(110)
        b=self.snap(110)
        i=next(x for x in b["incidents"] if x["key"]=="feed:recording:book")
        self.assertEqual(i["state"],"open")
        self.launcher(120)
        c=self.snap(120)
        same=next(x for x in c["incidents"] if x["key"]==i["key"])
        self.assertEqual(same["id"],i["id"])
        self.assertEqual(same["occurrences"],2)
        with Journal(self.path) as j:self.feed(j,130)
        self.launcher(130)
        d=self.snap(130)
        self.assertEqual(d["status"],"healthy",d)
        self.assertEqual(next(x for x in d["incidents"] if x["id"]==i["id"])["state"],"resolved")
        self.assertEqual(d["days"][0]["samples"],4)
        self.assertLess(d["days"][0]["health_score"],100)
        self.assertFalse(d["process_uptime_verified"])

    def test_missing_journal_does_not_clear_feed_incident(self):
        self.launcher(110)
        self.snap(110)
        self.path.unlink()
        self.launcher(120)
        r=self.snap(120)
        self.assertEqual(next(x for x in r["incidents"] if x["key"]=="feed:recording:book")["state"],"open")
        self.assertTrue(any(x["key"]=="journal:recording" and x["state"]=="open" for x in r["incidents"]))

    def test_recovery_between_reset_and_next_reset(self):
        with Journal(self.path) as j:
            j.append("X","feed_reset",103,dict(reason="feed_interrupted"),observed_ts=103)
            j.append("X","book",90,{},observed_ts=104) # invalid first post-reset quote
            self.feed(j,105)
            j.append("X","feed_reset",110,dict(reason="feed_interrupted"),observed_ts=110)
        r=journal_snapshot(self.path,"X",111)
        recent,older=r["recent_resets"]
        self.assertIsNone(recent["first_valid_book_at"])
        self.assertEqual(older["first_valid_book_at"],105)
        self.assertEqual(older["bracketed_gap_seconds"],5)
        self.assertFalse(r["streams"]["book"]["fresh"])

    def test_unknown_and_config_change(self):
        failed=check("feed:r:book","feed","fail","critical","stale")
        original=merge_incidents({},[failed],100)
        same=merge_incidents({"incidents":original},[dict(failed,state="unknown")],101)
        self.assertEqual(same[0]["state"],"open")
        changed=merge_incidents({"incidents":same},[failed],102,changed=True)
        self.assertEqual({x["state"] for x in changed},{"open","superseded"})
        self.assertNotEqual(changed[0]["id"],original[0]["id"])

    def test_read_api_stale_and_config_identity(self):
        r=self.snap(100)
        self.assertEqual(read_status(self.work,"X",self.c["configuration_id"],now=100)["status"],"healthy")
        self.assertEqual(read_status(self.work,"X",now=191)["status"],"stale")
        self.assertEqual(read_status(self.work,"X","wrong",now=100)["status"],"configuration_mismatch")
        before=self.path.read_bytes()
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.path,"X",production_dir=self.work,configuration_id=self.c["configuration_id"]))
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            with urlopen(f"http://127.0.0.1:{server.server_port}/observability?file=ignored") as response:
                q=json.load(response)
            self.assertEqual(q["checked_at"],r["checked_at"])
            self.assertFalse(q["execution_enabled"])
            self.assertEqual(before,self.path.read_bytes())
        finally:
            server.shutdown();server.server_close();thread.join()

    def test_invalid_report_and_clock_regression(self):
        self.snap(100)
        with self.assertRaises(ValueError):self.snap(99)
        self.work.joinpath(REPORT).write_text("{}")
        self.assertEqual(read_status(self.work,"X",now=100)["status"],"invalid")
