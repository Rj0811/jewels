import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

from api import handler
from execution_feasibility import simulate, run, read_report, summarize, validate_plan
from journal import Journal


def plan():
    return dict(quantities=[1,3,10],maker_rate=.001,taker_rate=.002,stress_taker_rate=.004,
                verified_linear_quote_settlement=True,verified_book_quantity_units=True,
                horizon_seconds=6,max_gap_seconds=2,entry_latency_seconds=.25,min_complete=1)


def candidate(t=100,side="BUY"):
    sign=1 if side=="BUY" else -1
    return dict(model="trend",side=side,trigger_ts=t-1,observed_ts=t,
                entry_reference=100,target_reference=100+10*sign,stop_reference=100-4*sign)


def book(bid,ask,depth=5):
    return dict(buy=[dict(price=bid,size=1),dict(price=bid-1,size=depth-1)],
                sell=[dict(price=ask,size=1),dict(price=ask+1,size=depth-1)])


def event(t,bid,ask,depth=5):
    return ("book",t,t,book(bid,ask,depth))


class FeasibilityTests(unittest.TestCase):
    def test_cost_waterfall_and_size(self):
        rows=simulate(candidate(),100,[event(101,99,100),event(102,110,111)],plan(),120)
        a,b,c=rows
        self.assertEqual([x["status"] for x in rows],["target","target","entry_unfilled"])
        self.assertAlmostEqual(a["mid_gross_points"],11)
        self.assertAlmostEqual(a["spread_points"],1)
        self.assertAlmostEqual(a["gross_fill_points"],10)
        self.assertAlmostEqual(a["net_points"],9.58)
        self.assertAlmostEqual(b["depth_slippage_points"],4/3)
        self.assertAlmostEqual(b["gross_fill_points"],10-4/3)
        self.assertLess(b["net_points"],a["net_points"])
        self.assertLess(b["stress_fee_net_points"],b["net_points"])
        self.assertGreater(b["maker_fee_only_net_points"],b["net_points"])
        self.assertNotIn("net_points",c)

    def test_sell_symmetric_and_exit_depth(self):
        rows=simulate(candidate(side="SELL"),100,[event(101,100,101),event(102,89,90,depth=1)],plan(),120)
        self.assertEqual([r["status"] for r in rows],["target","exit_unfilled","entry_unfilled"])
        self.assertAlmostEqual(rows[0]["net_points"],10-.002*190)
        self.assertTrue(rows[1]["entry_filled"])
        self.assertNotIn("net_points",rows[1])

    def test_reset_gap_quote_stale_and_boundary_censor(self):
        cases=[
            (("feed_reset",102,102,{}),"feed_reset"),
            (event(105,110,111),"book_gap_or_regression"),
            (("quote",102,102,{"bid":110,"ask":111}),"quote_without_depth"),
            (("book",98,102,book(110,111)),"stale_or_unordered_book"),
            (event(120,110,111),"insufficient_forward_books"),
            (("book",102,102,dict(book(110,111),source_exchange_ts=101)),"invalid_book"),
        ]
        for e,reason in cases:
            with self.subTest(reason=reason):
                a=simulate(candidate(),100,[event(101,99,100),e,event(103,110,111)],plan(),120)[0]
                self.assertEqual(a["status"],"censored")
                self.assertEqual(a["reason"],reason)
                self.assertNotIn("net_points",a)

    def test_latency_and_timeout_precedence(self):
        p=plan();p["horizon_seconds"]=2
        a=simulate(candidate(),100,[event(100.1,95,96),event(101,99,100),event(103,110,111)],p,120)[0]
        self.assertEqual(a["entry_ts"],101)
        self.assertEqual(a["status"],"timeout")
        a=simulate(candidate(),100,[("book",99.5,101,book(99,100)),event(103,110,111)],p,120)[0]
        self.assertEqual(a["status"],"censored")
        self.assertFalse(a["entry_filled"])

    def test_reviewed_plan_and_invalid_candidate(self):
        for k,v in [("verified_linear_quote_settlement",False),("verified_book_quantity_units",False),
                    ("taker_rate",None),("stress_taker_rate",.001),("quantities",[3,1]),("quantities",[1,1]),
                    ("max_gap_seconds",6),("entry_latency_seconds",2)]:
            p=plan();p[k]=v
            with self.subTest(k=k),self.assertRaises(ValueError):validate_plan(p)
        self.assertEqual(simulate({},100,[],plan(),120)[0]["status"],"invalid")

    def test_snapshot_report_context_and_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);db=root/"recording.sqlite";path=root/"execution-feasibility.json"
            with Journal(db) as j:
                c=candidate()
                j.append("X","candidate",99,c,observed_ts=100)
                j.append("X","intelligence",100,dict(candidate=c,facts=dict(regime="bullish_trend",volatility="expansion")),observed_ts=100)
                j.append("X","book",101,book(99,100),observed_ts=101)
                j.append("X","book",102,book(110,111),observed_ts=102)
                j.append("X","candidate",99,c,observed_ts=103)
                j.append("Y","candidate",99,c,observed_ts=103)
            before=db.read_bytes()
            r=run(db,"X",plan(),start=99,end=120)
            self.assertEqual(before,db.read_bytes())
            self.assertEqual(r["duplicate_records"],1)
            self.assertEqual(r["summary"][0]["regimes"]["bullish_trend"]["complete"],1)
            self.assertAlmostEqual(r["summary"][1]["paired_to_smallest"]["mean_net_delta_points"],-4/3)
            self.assertEqual(r["summary"][2]["paired_to_smallest"]["count"],0)
            self.assertIsNone(r["summary"][2]["overall"]["mean_net_points"])
            self.assertFalse(r["execution_enabled"])
            path.write_text(json.dumps(r))
            self.assertEqual(read_report(path,"X")["status"],"ready")
            self.assertEqual(read_report(path,"Y")["status"],"unavailable")
            server=ThreadingHTTPServer(("127.0.0.1",0),handler(db,"X",production_dir=root))
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                url=f"http://127.0.0.1:{server.server_port}"
                with urlopen(url+"/execution-feasibility?file=ignored") as response:
                    self.assertEqual(json.load(response)["status"],"ready")
                with urlopen(url) as response:self.assertIn(b'id="feasibilityRows"',response.read())
            finally:
                server.shutdown();server.server_close();thread.join()
            r["rows"][0]["net_points"]+=1
            r["summary"]=summarize(r["rows"],plan())
            path.write_text(json.dumps(r))
            self.assertEqual(read_report(path,"X")["status"],"unavailable")

    def test_empty_and_window_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"x.sqlite"
            with Journal(path):pass
            r=run(path,"X",plan(),start=100,end=120)
            self.assertEqual(r["summary"][0]["overall"]["total"],0)
            self.assertFalse(r["summary"][0]["overall"]["sample_minimum_met"])
            with self.assertRaises(ValueError):run(path,"X",plan(),start=100,end=100+32*86400)


if __name__=="__main__":unittest.main()
