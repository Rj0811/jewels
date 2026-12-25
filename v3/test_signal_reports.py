import json
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen
from urllib.error import HTTPError

from api import handler
from automation import services
from automation_config import load
from journal import Journal
from signal_analytics import IST
from signal_reports import generate, read_trends, eligible_at, merge

class SignalReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/"recording.sqlite"
        self.work=self.root/"operations"
        self.c=dict(work_dir=self.work,symbol="X",recording=dict(db=self.path,cost_points=.5))
        self.start=datetime(2026,12,23,tzinfo=IST)
        self.ts=self.start.timestamp()
        self.now=self.ts+3*86400+7200
        self.j=Journal(self.path)
        self.addCleanup(self.j.close)

    def add(self,kind,t,p,symbol="X"):
        self.j.append(symbol,kind,self.ts+t,p,observed_ts=self.ts+t)

    def signal(self,t,profit=True):
        p=dict(model="trend",side="BUY",trigger_ts=self.ts+t-1,observed_ts=self.ts+t,
               entry_reference=100,stop_reference=96,target_reference=110,executable=False)
        self.add("candidate",t,p)
        self.add("intelligence",t,dict(candidate=p,facts=dict(regime="trend")))
        self.add("quote",t+1,dict(bid=99,ask=100))
        self.add("quote",t+2,dict(bid=110 if profit else 96,ask=111 if profit else 97))

    def report(self,**kw):
        return read_trends(self.work,self.path,"X",kw.pop("cost",.5),now=kw.pop("now",self.now),**kw)

    def test_backfill_weighted_means_immutable_and_no_evidence(self):
        self.signal(10)
        for t in (10,20,30):
            self.signal(86400+t,False)
        # Observed zero-candidate day must not be confused with no evidence.
        self.add("intelligence",2*86400+15,dict(reasons=["incomplete evidence"],facts={"readiness":{"quote_fresh":False}}))
        before=self.path.read_bytes()
        r=generate(self.c,now=self.now)
        self.assertEqual(r["status"],"written")
        p=self.work/"signal-daily"/"2026-12-23.json"
        saved=p.read_bytes()
        result=self.report(days=7)
        self.assertEqual(result["summary"]["complete"],4)
        self.assertEqual(result["summary"]["observed_target_rate"],.25)
        self.assertEqual(result["summary"]["mean_net_points"],-1)
        self.assertEqual(result["models"]["trend"]["complete"],4)
        self.assertEqual(result["regimes"]["trend"]["targets"],1)
        self.assertEqual(result["day_status_counts"],{"no_decision_evidence":4,"loaded":3})
        self.assertEqual(result["rejection_reasons"],{"incomplete evidence":1})
        self.assertEqual(result["readiness"]["quote_fresh"],{"checked":1,"failed":1})
        self.assertEqual(generate(self.c,now=self.now)["status"],"already_exists")
        self.assertEqual(p.read_bytes(),saved)
        self.assertEqual(before,self.path.read_bytes())
        self.assertFalse(result["execution_enabled"])
        self.assertFalse(result["completeness_verified"])
        self.assertIsNone(result["live_probability"])

    def test_waits_for_horizon_crossing_midnight(self):
        self.signal(86399)
        day=self.start.date()
        now=eligible_at(day)-1
        r=generate(self.c,now=now)
        self.assertIn("2026-12-23",r["awaiting_horizon"])
        self.assertEqual(self.report(now=now)["days"][-1]["status"],"awaiting_horizon")
        self.assertFalse((self.work/"signal-daily"/"2026-12-23.json").exists())
        generate(self.c,now=now+1)
        r=self.report(now=now+1)
        self.assertEqual(r["summary"]["targets"],1)

    def test_missing_invalid_cost_and_origin_are_not_zero(self):
        self.signal(10)
        self.assertIsNone(self.report()["summary"])
        generate(self.c,now=self.now)
        r=self.report(cost=0)
        self.assertIsNone(r["summary"])
        self.assertEqual(r["days"][-3]["status"],"cost_mismatch")
        r=read_trends(self.work,self.root/"other.sqlite","X",.5,now=self.now)
        self.assertIsNone(r["summary"])
        self.assertEqual(r["days"][-3]["status"],"unavailable")
        p=self.work/"signal-daily"/"2026-12-23.json"
        payload=json.loads(p.read_text())
        payload["summary"]["targets"]=2
        p.write_text(json.dumps(payload))
        self.assertEqual(self.report()["days"][-3]["status"],"unavailable")
        self.assertEqual(generate(self.c,now=self.now)["status"],"already_exists")
        self.assertEqual(json.loads(p.read_text())["summary"]["targets"],2)

    def test_gap_not_completed(self):
        t=10
        p=dict(model="trend",side="BUY",trigger_ts=self.ts+t-1,observed_ts=self.ts+t,
               entry_reference=100,stop_reference=96,target_reference=110)
        self.add("candidate",t,p)
        self.add("quote",t+1,dict(bid=99,ask=100))
        self.add("feed_reset",t+2,{})
        self.add("quote",t+3,dict(bid=110,ask=111))
        generate(self.c,now=self.now)
        r=self.report()
        self.assertEqual(r["summary"]["censored"],1)
        self.assertIsNone(r["summary"]["mean_net_points"])
        self.assertIsNone(r["summary"]["observed_target_rate"])

    def test_report_http_and_recording_db_isolation(self):
        self.signal(10)
        generate(self.c,now=self.now)
        paper=self.root/"paper.sqlite"
        with Journal(paper):
            pass
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(paper,"X",
                    production_dir=self.work,recording_db=self.path,signal_cost_points=.5))
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            base=f"http://127.0.0.1:{server.server_port}"
            from unittest.mock import patch
            with patch("signal_analytics.time.time",return_value=self.now):
                with urlopen(base+"/signal-analytics?date=2026-12-23",timeout=5) as r:
                    result=json.load(r)
            self.assertEqual(result["summary"]["total"],1)
            self.assertEqual(result["cost_points"],.5)
            with urlopen(base+"/performance",timeout=5) as r:
                self.assertEqual(json.load(r)["closed_trades"],0)
            # Pin the clock to the fixture's report time.
            with patch("signal_reports.time.time",return_value=self.now):
                with urlopen(base+"/signal-trends?days=7",timeout=5) as r:
                    self.assertEqual(json.load(r)["summary"]["targets"],1)
            with self.assertRaises(HTTPError) as exc:
                urlopen(base+"/signal-trends?days=15",timeout=5)
            self.assertEqual(exc.exception.code,400)
            with urlopen(base,timeout=5) as r:
                self.assertIn(b'id="trendRows"',r.read())
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_automation_routes_recording_and_cost(self):
        from test_paper_replay import config
        account=self.root/"account.json";account.write_text(json.dumps(config()))
        cfg=self.root/"automation.json"
        cfg.write_text(json.dumps(dict(symbol="X",work_dir="operations",dashboard_port=8765,daily_report=True,
                     recording=dict(db="recording.sqlite",tick=1,target=10,stop=4,cost_points=.5,historical_bootstrap=False),
                     paper=dict(db="paper.sqlite",tick=1,target=10,stop=4,config="account.json",historical_bootstrap=False))))
        cmd=services(load(cfg))["dashboard"]
        self.assertEqual(cmd[cmd.index("--db")+1],str(self.root/"paper.sqlite"))
        self.assertEqual(cmd[cmd.index("--recording-db")+1],str(self.path))
        self.assertEqual(cmd[cmd.index("--signal-cost-points")+1],"0.5")

if __name__=="__main__":
    unittest.main()
