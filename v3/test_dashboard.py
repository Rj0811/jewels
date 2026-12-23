import json
import tempfile
import threading
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import urlopen
from urllib.error import HTTPError

from api import handler
from dashboard_data import market_snapshot, read_reports
from journal import Journal
from test_paper import ledger, candidate, quote
from test_walk_forward import evaluate, fixture
from test_ablation import settings
from ablation import compare_segments
from research_policies import POLICIES
import test_paper_replay


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/"journal.sqlite"

    def save(self,name,data):
        path=self.root/(name+".json")
        path.write_text(json.dumps(data))
        return path

    def test_snapshot_reset_freshness_and_read_only(self):
        with Journal(self.path) as j:
            def add(kind,t,payload,symbol="X"):
                return j.append(symbol,kind,t,payload,observed_ts=t)
            add("book",100,{"buy":[],"sell":[]})
            add("intelligence",100,{"decision":"WAIT"})
            add("candidate",100,{"model":"old"})
            add("risk",100,{"allowed":False})
            add("feed_reset",101,{"reason":"interrupt"})
            add("trade",102,{"price":100,"size":2,"side":"buy"})
            add("book",102,{"buy":[],"sell":[]},"OTHER")
        before=self.path.read_bytes()
        s=market_snapshot(self.path,"X",tick=1,now=103)
        self.assertEqual(s["as_of"],102)
        self.assertTrue(s["market_fresh"])
        self.assertFalse(s["book_fresh"])
        self.assertFalse(s["intelligence"]["fresh"])
        self.assertIsNone(s["candidate"])
        self.assertIsNone(s["risk"])
        self.assertEqual(len(s["trades"]),1)
        self.assertFalse(s["feed_verified"])
        self.assertFalse(s["execution_enabled"])
        self.assertIsNone(s["live_probability"])
        archived=market_snapshot(self.path,"X",now=1000)
        self.assertEqual(archived["as_of"],102)
        self.assertFalse(archived["market_fresh"])
        self.assertEqual(before,self.path.read_bytes())

    def test_paper_recovery_independent_of_reset(self):
        with Journal(self.path) as j:
            p=ledger(j)
            self.assertTrue(p.consider(candidate(),quote(),100)["allowed"])
            j.append("X","feed_reset",101,{},observed_ts=101)
        s=market_snapshot(self.path,"X",now=102)
        self.assertTrue(s["paper"]["available"])
        self.assertEqual(s["paper"]["position"]["quantity"],9)
        self.assertIsNone(s["as_of"])
        self.assertEqual(s["paper"]["performance"]["closed_trades"],0)

    def test_broken_ledger_isolated(self):
        with Journal(self.path) as j:
            j.append("X","paper_exit",100,{"candidate_id":"unknown"},observed_ts=100)
            j.append("X","trade",101,{"price":100,"size":1,"side":"buy"},observed_ts=101)
        s=market_snapshot(self.path,"X",now=102)
        self.assertFalse(s["paper"]["available"])
        self.assertTrue(s["market_fresh"])

    def test_report_projections_from_evaluators(self):
        audit=dict(symbol="X",basic_quality_check=True,execution_enabled=False,completeness_verified=False)
        common=dict(symbol="X",eligible=True,audit=audit,execution_enabled=False,live_probability=None)
        w=evaluate([fixture()],calibrate=True,min_samples=1,calibration_min_folds=1)
        s=fixture()
        s["policies"]={name:s["candidates"] for name in POLICIES}
        ab=compare_segments([s],**settings())
        # Use the existing deterministic feed fixture and fake strategy to exercise
        # the real paper report producer, not a hand-written approximation.
        case=test_paper_replay.PaperReplayTests()
        case.setUp()
        try:
            case.write()
            paper=case.simulate()
        finally:
            case.doCleanups()
        paths=dict(audit=self.save("audit",audit),
                   walk_forward=self.save("walk",dict(common,evaluation=w)),
                   ablation=self.save("ablation",dict(common,evaluation=ab)),
                   paper=self.save("paper",paper))
        r=read_reports(paths,"X")
        for kind,v in r["reports"].items():
            self.assertEqual(v["status"],"ready",kind)
        self.assertEqual(r["reports"]["walk_forward"]["overall"]["total"],3)
        self.assertEqual(len(r["reports"]["walk_forward"]["calibration"]["bins"]),10)
        self.assertEqual(len(r["reports"]["ablation"]["policies"]),7)
        self.assertEqual(r["reports"]["paper"]["performance"]["closed_trades"],1)
        self.assertFalse(r["execution_enabled"])
        self.assertIsNone(r["live_probability"])

    def test_invalid_reports_are_independent(self):
        a=dict(symbol="X",basic_quality_check=False,execution_enabled=False)
        blocked=dict(symbol="X",eligible=False,audit=a,execution_enabled=False)
        paths=dict(audit=self.save("audit",a),walk_forward=self.save("walk",blocked),
                   ablation=self.save("ablation",dict(blocked,execution_enabled=True)),
                   paper=self.root/"missing.json")
        r=read_reports(paths,"X")["reports"]
        self.assertEqual([r[k]["status"] for k in paths],["blocked","blocked","unavailable","unavailable"])
        self.assertTrue(all(v["status"]=="not_configured" for v in read_reports({},"X")["reports"].values()))
        self.assertEqual(read_reports({"audit":paths["audit"]},"Y")["reports"]["audit"]["status"],"unavailable")
        paths["walk_forward"].write_text('{"symbol":"X","eligible":NaN}')
        self.assertEqual(read_reports(paths,"X")["reports"]["walk_forward"]["status"],"unavailable")

    def test_http_dashboard_and_report_routes(self):
        with Journal(self.path):
            pass
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.path,"X"))
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        def get(route):
            return urlopen("http://127.0.0.1:"+str(server.server_port)+route,timeout=3)
        try:
            with get("/dashboard") as r:
                self.assertFalse(json.load(r)["execution_enabled"])
            with get("/research?file="+str(self.path)) as r:
                self.assertEqual(json.load(r)["reports"]["audit"]["status"],"not_configured")
            for route,content in [("/","text/html"),("/dashboard.js","text/javascript"),("/dashboard.css","text/css")]:
                with get(route) as r:
                    self.assertIn(content,r.headers["Content-Type"])
                    self.assertIn("script-src 'self'",r.headers["Content-Security-Policy"])
                    self.assertEqual(r.headers["Cache-Control"],"no-store")
                    self.assertTrue(r.read())
            with self.assertRaises(HTTPError) as err:
                get("/dashboard?tick=nan")
            self.assertEqual(err.exception.code,400)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
