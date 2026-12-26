import json
import unittest
import threading
from http.server import ThreadingHTTPServer
from urllib.request import urlopen
from api import handler

import adaptive_shadow as shadow
import depth_exit_replay as ex
import depth_research as dr
import opportunity_review as review
import position_research as pr
from journal import Journal
import test_position_research as fixtures


def plan(**kw):
    return dict(dict(quantity=2,quantity_step=1,min_quantity=1,taker_rate=0,stress_taker_rate=.0001,
        additional_cost_points=0,entry_latency_seconds=.25,exit_latency_seconds=.25,max_gap_seconds=5,
        verified_linear_quote_settlement=True,verified_book_quantity_units=True,verified_quantity_step=True),**kw)


def book(b,a,bs=5,as_=5):
    return dict(buy=[dict(price=b,size=bs)],sell=[dict(price=a,size=as_)])


class DepthReplayTests(unittest.TestCase):
    def setUp(self):
        self.j=Journal(":memory:");self.addCleanup(self.j.close)
        self.t=review.midnight("2026-12-26");self.p=dict(side="BUY",stop_reference=96,target_reference=110)
        self.seq=self.add("structure_candidate",0,self.p)

    def add(self,k,offset,p):
        return self.j.append("X",k,self.t+offset,p,observed_ts=self.t+offset)

    def path(self,values):
        for i,b,a,*sizes in values:self.add("book",i,book(b,a,*sizes))

    def replay(self,policy="half_1r_breakeven",**kw):
        return ex.replay(self.j.db,"X",self.seq,self.t,self.p,self.t+review.PURGE_SECONDS,.1,policy,plan(**kw),
            through_seq=self.j.db.execute("SELECT MAX(seq) FROM events").fetchone()[0])

    def test_same_entry_partial_and_delayed_breakeven(self):
        self.path([(1,99.9,100),(2,104,104.1),(3,104,104.1),(4,100,100.1),(5,100,100.1),(6,96,96.1),(7,96,96.1)])
        r=self.replay();m=r["half_1r_breakeven"];f=r[ex.BASELINE]
        self.assertEqual(m["net_r"],.5);self.assertEqual(f["net_r"],-1)
        self.assertEqual(m["scale_out_filled"],1);self.assertEqual(m["exit_ts"],self.t+5)
        self.assertLess(m["stressed_r"],m["net_r"]);self.assertEqual(m["entry"],f["entry"])

    def test_partial_terminal_latches_after_reversal(self):
        self.path([(1,99.9,100),(2,110,110.1),(3,110,110.1,1,5),(4,109,109.1,3,5)])
        r=self.replay(quantity=4)[ex.BASELINE]
        self.assertEqual(r["status"],"target");self.assertEqual(r["fill_count"],2)
        self.assertEqual(r["partial_fill_count"],1);self.assertEqual(r["net_points_requested"],9.25)

    def test_terminal_without_future_book_unresolved(self):
        self.path([(1,99.9,100),(2,110,110.1)])
        r=self.replay()[ex.BASELINE]
        self.assertEqual(r["status"],"exit_unfilled");self.assertEqual(r["remaining_quantity"],2)
        self.assertIsNone(r["net_r"]);self.assertIsNone(r["exit_ts"])

    def test_partial_entry_normalized_by_requested_quantity(self):
        self.path([(1,99.9,100,5,2),(2,110,110.1),(3,110,110.1)])
        r=self.replay(quantity=4)[ex.BASELINE]
        self.assertEqual(r["entry_quantity"],2);self.assertEqual(r["net_points_requested"],5)

    def test_depth_vwap_entry_rr_rejected(self):
        b=book(99.9,100,5,1);b["sell"].append(dict(price=102,size=1))
        self.add("book",1,b)
        r=self.replay()[ex.BASELINE];self.assertEqual(r["status"],"entry_rejected")
        self.assertEqual(r["entry_quantity"],0)

    def test_quote_only_and_invalid_grid_fail_closed(self):
        self.add("quote",1,dict(bid=99.9,ask=100))
        self.assertEqual(self.replay()[ex.BASELINE]["reason"],"quote_without_depth")
        with self.assertRaises(ValueError):ex.validate_plan(plan(quantity=1.5))
        with self.assertRaises(ValueError):ex.validate_plan(plan(verified_quantity_step=False))

    def test_feed_reset_marks_remaining_exposure(self):
        self.path([(1,99.9,100)]);self.add("feed_reset",2,dict())
        r=self.replay()[ex.BASELINE]
        self.assertEqual(r["status"],"censored");self.assertEqual(r["remaining_quantity"],2)
        self.assertEqual(r["reason"],"feed_reset");self.assertIsNone(r["net_r"])

    def test_sell_uses_bid_entry_ask_exit(self):
        self.p=dict(side="SELL",stop_reference=104,target_reference=90)
        self.path([(1,100,100.1),(2,95.9,96),(3,95.9,96),(4,99.9,100),(5,99.9,100),(6,103.9,104),(7,103.9,104)])
        r=self.replay()
        self.assertEqual(r[ex.BASELINE]["net_r"],-1)
        self.assertEqual(r["half_1r_breakeven"]["net_r"],.5)

    def test_gap_and_off_grid_depth(self):
        self.path([(1,99.9,100),(7,110,110.1)])
        self.assertEqual(self.replay()[ex.BASELINE]["reason"],"book_gap_or_regression")
        self.assertEqual(self.replay()[ex.BASELINE]["remaining_quantity"],2)

    def test_multi_level_fill_slippage(self):
        b=book(99.9,100,5,1);b["sell"].append(dict(price=100.2,size=1))
        self.add("book",1,b);self.path([(2,110,110.1),(3,110,110.1)])
        r=self.replay()[ex.BASELINE]
        self.assertAlmostEqual(r["entry"],100.1)
        self.assertAlmostEqual(r["entry_slippage_points"],.1)
        self.assertAlmostEqual(r["net_points_requested"],9.9)

    def test_unfillable_partial_lot(self):
        self.path([(1,99.9,100,5,1),(2,110,110.1),(3,110,110.1)])
        r=self.replay()["half_1r_breakeven"]
        self.assertFalse(r["partial_lot_compatible"]);self.assertEqual(r["scale_out_filled"],0)


class DepthCampaignTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.PositionResearchTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.f.qualify();pr.start(self.f.c,now=self.f.begin)

    def record_window(self,start,depth=True):
        f=self.f;records=[];opps={day*1440+1+i*62:i<11 for day in range(3) for i in range(20)}
        for m in range(1,11*1440):
            t=(int(start)//60)*60+m*60
            if m in opps:records.append(("structure_candidate",t,t,json.dumps(f.candidate(t))))
            records.append(("structure_scan",t,t,json.dumps(f.scan(t))))
            if m in opps:
                values=[(1,99.9,100),(2,104,104.1),(3,104,104.1)]
                values+= [(4,100,100.1),(5,100,100.1),(6,96,96.1),(7,96,96.1)] if opps[m] else [(4,110,110.1),(5,110,110.1)]
                records.extend(("book" if depth else "quote",t+i,t+i,json.dumps(book(b,a) if depth else dict(bid=b,ask=a))) for i,b,a in values)
        with f.j.db:f.j.db.executemany("INSERT INTO events(symbol,kind,exchange_ts,observed_ts,payload) VALUES('X',?,?,?,?)",records)

    def test_completed_review_and_disjoint_forward(self):
        f=self.f;self.record_window(f.begin)
        end=f.begin+shadow.DURATION
        prior=pr.update(f.c,now=end);self.assertEqual(prior["status"],pr.FORWARD_PASS)
        f.add("book",end+1,book(99.9,100))
        r=dr.run_review(f.c,plan(),now=end+1);self.assertEqual(r["status"],dr.PASS,r)
        self.assertEqual(r["metrics"]["complete_pairs"],60)
        self.assertEqual(dr.run_review(f.c,plan(),now=end+1),r)
        with self.assertRaisesRegex(ValueError,"locked"):dr.run_review(f.c,plan(quantity=3),now=end+1)
        s=dr.start(f.c,now=end+1);self.assertEqual(s["status"],"collecting")
        self.assertGreaterEqual(s["start"],end)
        self.record_window(s["start"])
        final=dr.update(f.c,now=s["end"]);self.assertEqual(final["status"],dr.FORWARD_PASS,final)
        self.assertEqual(final["metrics"]["complete_pairs"],60)
        self.assertFalse(final["execution_enabled"]);self.assertEqual(dr.read_report(f.work,"X")["forward"],final)
        with ThreadingHTTPServer(("127.0.0.1",0),handler(f.db,"X",production_dir=f.work)) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/depth-research") as res:payload=json.load(res)
                self.assertEqual(payload["forward"],final)
                self.assertNotIn("rows",payload["review"]);self.assertFalse(payload["execution_enabled"])
            finally:server.shutdown();thread.join()
        path=f.work/dr.STATE;data=json.loads(path.read_text())
        data["rows"][0]["depth"][ex.BASELINE]["remaining_quantity"]=99
        path.write_text(json.dumps(data))
        self.assertEqual(dr.read_report(f.work,"X")["forward"]["status"],"unavailable")

    def test_quote_only_cannot_qualify_depth(self):
        f=self.f;self.record_window(f.begin,False);end=f.begin+shadow.DURATION
        self.assertEqual(pr.update(f.c,now=end)["status"],pr.FORWARD_PASS)
        r=dr.run_review(f.c,plan(),now=end)
        self.assertEqual(r["status"],"depth_review_rejected")
        self.assertEqual(r["metrics"]["complete_pairs"],0)
        with self.assertRaisesRegex(ValueError,"no passing"):dr.start(f.c,now=end)

    def test_wait_for_prior_finalization(self):
        with self.assertRaises(ValueError):dr.run_review(self.f.c,plan(),now=self.f.begin)


if __name__=="__main__":unittest.main()
