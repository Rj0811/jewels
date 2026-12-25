import json
from datetime import datetime
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen
from urllib.error import HTTPError
from journal import Journal
from signal_analytics import analyze, IST
from api import handler


class SignalAnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/"journal.sqlite"
        self.j = Journal(self.path)
        self.addCleanup(self.j.close)
        self.start = datetime(2026,12,24,tzinfo=IST).timestamp()

    def add(self,kind,offset,payload,symbol="X"):
        ts=self.start+offset
        self.j.append(symbol,kind,ts,payload,observed_ts=ts)

    def candidate(self,offset,side="BUY",model="test"):
        ts=self.start+offset
        sign=1 if side=="BUY" else -1
        p=dict(model=model,side=side,trigger_ts=ts-2,observed_ts=ts-1,
               entry_reference=100,target_reference=100+10*sign,
               stop_reference=100-4*sign,executable=False)
        self.add("candidate",offset,p)
        return p

    def quote(self,t,bid,ask,symbol="X"):
        self.add("quote",t,dict(bid=bid,ask=ask),symbol)

    def report(self,now=90000,cost=0):
        return analyze(self.path,"X","2026-12-24",now=self.start+now,cost_points=cost)

    def test_targets_stops_context_and_rejection_counts(self):
        p=self.candidate(10)
        self.add("intelligence",10,dict(candidate=p,facts=dict(regime="trend",readiness={"ready":True})))
        self.quote(11,99,100)
        self.quote(12,110,111)
        self.add("intelligence",15,dict(candidate=None,reasons=["incomplete evidence","incomplete evidence"],facts={"readiness":{"ready":False}}))
        self.add("intelligence",16,dict(candidate=None,reasons=["incomplete evidence"]))
        self.candidate(20,"SELL","other")
        self.quote(21,100,101)
        self.quote(22,103,104)
        self.add("candidate",23,p) # duplicate in same day
        before=self.path.read_bytes()
        r=self.report(cost=.5)
        self.assertEqual(r["summary"]["complete"],2)
        self.assertEqual(r["summary"]["targets"],1)
        self.assertEqual(r["summary"]["stops"],1)
        self.assertEqual(r["signals"][0]["net_points"],9.5)
        self.assertEqual(r["signals"][1]["net_points"],-4.5)
        self.assertEqual(r["summary"]["observed_target_rate"],.5)
        self.assertEqual(r["regimes"]["trend"]["targets"],1)
        self.assertEqual(r["rejection_reasons"],{"incomplete evidence":2})
        self.assertEqual(r["readiness"]["ready"],{"checked":2,"failed":1})
        self.assertEqual(r["duplicate_records"],1)
        self.assertEqual(before,self.path.read_bytes())
        self.assertFalse(r["execution_enabled"])
        self.assertIsNone(r["live_probability"])

    def test_reset_and_gap_censor_even_if_later_target(self):
        self.candidate(10)
        self.quote(11,99,100)
        self.add("feed_reset",12,{})
        self.quote(13,111,112)
        self.candidate(20)
        self.quote(21,99,100)
        self.quote(30,111,112)
        r=self.report()
        self.assertEqual([x["reason"] for x in r["signals"]],["feed_reset","quote_gap"])
        self.assertEqual(r["signals"][1]["gap_seconds"],9)
        self.assertIsNone(r["summary"]["observed_target_rate"])
        self.assertIsNone(r["signals"][0]["net_points"])

    def test_pending_then_censored(self):
        self.candidate(10)
        self.quote(11,99,100)
        self.assertEqual(self.report(now=12)["summary"]["pending"],1)
        self.assertEqual(self.report(now=30)["summary"]["censored"],1)

    def test_day_boundary_and_symbol_isolation(self):
        self.candidate(86399)
        self.quote(86400,99,100,"OTHER")
        self.quote(86401,99,100)
        self.quote(86402,110,111)
        self.candidate(86403)
        r=self.report()
        self.assertEqual(r["summary"]["total"],1)
        self.assertEqual(r["summary"]["targets"],1)

    def test_same_receipt_reset_and_clock_reversal(self):
        self.candidate(10)
        self.add("feed_reset",10,{})
        self.quote(11,99,100)
        self.candidate(20)
        self.quote(19,99,100)
        self.assertEqual([x["reason"] for x in self.report()["signals"]],
                         ["feed_reset","non_increasing_quote_time"])

    def test_zero_candidate_and_invalid_payload(self):
        self.assertEqual(self.report()["summary"]["total"],0)
        self.add("candidate",20,{"model":"bad"})
        self.assertEqual(self.report()["summary"]["invalid"],1)

    def test_http_route_and_assets(self):
        self.candidate(10)
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.path,"X"))
        t=threading.Thread(target=server.serve_forever,daemon=True)
        t.start()
        try:
            base=f"http://127.0.0.1:{server.server_port}"
            from unittest.mock import patch
            with patch("signal_analytics.time.time",return_value=self.start+90000):
                with urlopen(base+"/signal-analytics?date=2026-12-24",timeout=5) as response:
                    r=json.load(response)
            self.assertEqual(r["summary"]["total"],1)
            with self.assertRaises(HTTPError) as err:
                urlopen(base+"/signal-analytics?date=wrong",timeout=5)
            self.assertEqual(err.exception.code,400)
            with urlopen(base,timeout=5) as response:
                self.assertIn(b'id="signalsTab"',response.read())
            with urlopen(base+"/dashboard.js",timeout=5) as response:
                self.assertIn(b'/signal-analytics?',response.read())
        finally:
            server.shutdown()
            server.server_close()
            t.join()


if __name__=="__main__":
    unittest.main()
