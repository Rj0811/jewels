import copy
import json
import tempfile
import threading
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

import adaptive_shadow as shadow
import context_research as cr
import market_context as mc
import opportunity_review as review
from api import handler
from journal import Journal
from liquidity import Liquidity
from regime import Bar
from test_adaptive_qualification import fixture, recalc


def attach(p,t,aligned=True,*,depth=.5):
    d="bullish" if p["side"]=="BUY" else "bearish"
    other="bearish" if d=="bullish" else "bullish"
    p["biases"]={k:d if aligned else other for k in mc.FRAMES}
    p["session_utc"]=mc.session(t)
    p["market_context"]=dict(version=mc.VERSION,observed_ts=t,session_utc=p["session_utc"],
            biases=p["biases"],regime=d+"_trend" if aligned else other+"_trend",volatility="normal",
            depth_imbalance=depth if aligned else -depth if depth is not None else None,
            liquidity=mc.depth_state(depth if aligned else -depth if depth is not None else None),
            spread_ticks=3,spread="normal")
    return p


def contextual_fixture(start="2026-12-15",reversal=False):
    s=fixture(start,holdout_reversal=reversal)
    for name,part in s["partitions"].items():
        for r in part["rows"]:
            attach(r["candidate"],r["recorded_ts"],bool(r["candidate"]["raid"]))
        recalc(s,name)
    return s


class MarketContextTests(unittest.TestCase):
    def test_fixed_utc_buckets_and_unknowns(self):
        t=review.midnight("2026-12-24")+5.5*3600
        self.assertEqual([mc.session(t+h*3600) for h in (0,8,13,21)],list(mc.SESSIONS))
        x=mc.capture([],t,{},bid=99,ask=100,quote_ts=t-6,tick=.1,depth_imbalance=.9)
        self.assertEqual(x["volatility"],"unknown")
        self.assertEqual(x["spread"],"unknown")
        self.assertEqual(x["liquidity"],"unknown")
        self.assertEqual(mc.alignment(x,"BUY"),"unknown")
        self.assertFalse(mc.features({"side":"BUY"},x)["context_depth_aligned"])

    def test_closed_candles_and_side_alignment_no_future(self):
        t=review.midnight("2026-12-24")
        bars=[Bar(t+i*60,100+i,102+i,99+i,101+i) for i in range(61)]
        now=t+61*60
        b={f:"bullish" for f in mc.FRAMES}
        x=mc.capture(bars,now,b,bid=100,ask=100.2,quote_ts=now,tick=.1,depth_imbalance=.2)
        future=bars+[Bar(now,1,10000,1,500)]
        self.assertEqual(x,mc.capture(future,now,b,bid=100,ask=100.2,quote_ts=now,tick=.1,depth_imbalance=.2))
        self.assertEqual(x["spread"],"tight")
        self.assertTrue(mc.features({"side":"BUY"},x)["context_htf_and_depth_aligned"])
        self.assertFalse(mc.features({"side":"SELL"},x)["context_htf_and_depth_aligned"])
        self.assertEqual(mc.capture(bars[:-2]+bars[-1:],now,b,bid=100,ask=100.2,quote_ts=now,tick=.1)["regime"],"unknown")

    def test_same_book_pressure_and_no_future_depth(self):
        with Journal(":memory:") as j:
            t=review.midnight("2026-12-24")
            book=dict(buy=[{"price":100,"size":3}],sell=[{"price":100.1,"size":1}])
            j.append("X","book",t,book,observed_ts=t)
            seq=j.append("X","intelligence",t+1,{},observed_ts=t+1)
            j.append("X","book",t+1,dict(buy=[{"price":100,"size":1}],sell=[{"price":100.1,"size":9}]),observed_ts=t+1)
            liq=Liquidity(.1);liq.ingest(t,book["buy"],book["sell"])
            q=review.quote_at(j.db,"X",seq,t+1,0,tick=.1)
            self.assertEqual(q["depth_imbalance"],liq.context_imbalance(t+1,100,100.1,t))
            self.assertEqual(q["depth_imbalance"],.5)
            self.assertIsNone(liq.context_imbalance(t+6,100,100.1,t))
            self.assertIsNone(liq.context_imbalance(t+1,100,100.1,t+1))

    def test_tampered_context_rejected(self):
        p=contextual_fixture()["partitions"]["development"]["rows"][0]["candidate"]
        p["market_context"]["liquidity"]="ask_heavy"
        with self.assertRaises(ValueError):mc.candidate_context(p,p["observed_ts"])


class ContextResearchTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);self.db=self.root/"recording.sqlite"
        self.work=self.root/"ops";self.work.mkdir()
        self.c=dict(symbol="X",work_dir=self.work,recording=dict(db=self.db,tick=.1,cost_points=0))
        self.j=Journal(self.db);self.addCleanup(self.j.close)
        self.begin=review.midnight("2026-12-26")
        self.source=contextual_fixture()
        for i in range(self.source["source_end_seq"]):
            self.add("quote",self.begin-1000+i,dict(bid=99.9,ask=100))
        self.add("quote",self.begin,dict(bid=99.9,ask=100))

    def add(self,k,t,p):
        self.j.append("X",k,t,p,observed_ts=t)

    def qualify(self,source=None):
        return cr.publish(self.c,self.source if source is None else source)

    def candidate(self,t,aligned=True):
        return attach(dict(model="liquidity_raid_reversal" if aligned else "structure_continuation",
                    side="BUY",trigger_ts=t,observed_ts=t,entry_reference=100,stop_reference=96,
                    target_reference=110,estimated_net_rr=2.5,cost_points=0,
                    raid={"ts":t-60} if aligned else None,version=shadow.VERSION,
                    executable=False,execution_enabled=False,live_probability=None),t,aligned)

    def scan(self,t):
        return dict(trigger_ts=t,observed_ts=t,version=shadow.VERSION,reasons=[],candidate_count=0,
                    execution_enabled=False,live_probability=None)

    def test_development_selection_and_single_holdout(self):
        q=self.qualify()
        self.assertEqual(q["status"],cr.PASS)
        self.assertEqual(q["selected_policy"],"context_all_higher_aligned")
        self.assertEqual(q["holdout"]["policy"],q["selected_policy"])
        self.assertEqual(q["holdout"]["selected_complete"],33)
        self.assertTrue(q["holdout"]["gates"]["known_context"])
        self.assertIn("model:liquidity_raid_reversal:session_utc",q["development_context"])
        self.assertFalse(q["execution_enabled"])
        self.assertEqual(self.qualify(),q)

    def test_holdout_rejects_without_reselecting(self):
        q=self.qualify(contextual_fixture(reversal=True))
        self.assertEqual(q["selected_policy"],"context_all_higher_aligned")
        self.assertEqual(q["status"],"holdout_rejected")

    def test_legacy_and_missing_known_context_fail_closed(self):
        q=self.qualify(fixture())
        self.assertIsNone(q["holdout"])
        self.assertEqual(q["status"],"no_development_proposal")
        s=self.source["partitions"]["development"]
        for r in s["rows"]:
            p=r["candidate"];p["market_context"]["depth_imbalance"]=None;p["market_context"]["liquidity"]="unknown"
        m=cr.evaluate(cr.sample(s,0),"context_depth_aligned")
        self.assertFalse(m["gates"]["known_context"])
        self.assertEqual(m["known_context_fraction"],0)

    def test_holdout_overlap_is_reserved(self):
        self.qualify()
        with self.assertRaisesRegex(ValueError,"reserved"):
            self.qualify(contextual_fixture("2026-12-16"))

    def test_forward_freezes_context_qualification_and_no_governance(self):
        q=self.qualify();r=cr.start(self.c,now=self.begin)
        self.assertEqual(r["selected_policy"],q["selected_policy"])
        self.assertEqual(r["status"],"collecting")
        self.assertEqual(r["metrics"]["complete"],0)
        self.assertFalse((self.work/shadow.STATE_FILE).exists())
        self.assertFalse((self.work/"strategy-governance.json").exists())
        # A later historical file must not change the forward rule.
        (self.work/cr.REPORT).write_text("{}")
        t=self.begin+60
        self.add("structure_candidate",t,self.candidate(t));self.add("structure_scan",t,self.scan(t))
        self.add("quote",t+1,dict(bid=99.9,ask=100));self.add("quote",t+2,dict(bid=110,ask=110.1))
        r=cr.update(self.c,now=t+2)
        self.assertEqual(r["metrics"]["complete"],0)
        r=cr.update(self.c,now=t+review.PURGE_SECONDS)
        self.assertEqual(r["metrics"]["complete"],1)
        self.assertEqual(r["metrics"]["selected_complete"],1)
        self.assertEqual(r["status"],"collecting")
        self.assertFalse(r["automatic_promotion"])

    def test_missing_context_in_forward_never_passes_gate(self):
        self.qualify();cr.start(self.c,now=self.begin)
        t=self.begin+60;p=self.candidate(t);del p["market_context"]
        self.add("structure_candidate",t,p);self.add("structure_scan",t,self.scan(t))
        self.add("quote",t+1,dict(bid=99.9,ask=100));self.add("quote",t+2,dict(bid=110,ask=110.1))
        r=cr.update(self.c,now=t+review.PURGE_SECONDS)
        self.assertFalse(r["metrics"]["gates"]["versioned_context"])
        self.assertEqual(r["metrics"]["selected_complete"],0)

    def test_full_independent_campaign_passes_only_at_end(self):
        self.qualify();cr.start(self.c,now=self.begin)
        records=[]
        opp={day*1440+1+j*62:j<11 for day in range(3) for j in range(20)}
        for minute in range(1,11*1440):
            t=self.begin+minute*60
            if minute in opp:
                records.append(("structure_candidate",t,t,json.dumps(self.candidate(t,opp[minute]))))
            records.append(("structure_scan",t,t,json.dumps(self.scan(t))))
            if minute in opp:
                price=110 if opp[minute] else 96
                records.extend([("quote",t+1,t+1,json.dumps(dict(bid=99.9,ask=100))),
                                ("quote",t+2,t+2,json.dumps(dict(bid=price,ask=price+.1)))])
        with self.j.db:self.j.db.executemany("INSERT INTO events(symbol,kind,exchange_ts,observed_ts,payload) VALUES('X',?,?,?,?)",records)
        r=cr.update(self.c,now=self.begin+12*86400)
        self.assertEqual(r["status"],"collecting")
        self.assertTrue(r["metrics"]["passes"])
        r=cr.update(self.c,now=self.begin+shadow.DURATION)
        self.assertEqual(r["status"],cr.FORWARD_PASS)
        self.assertTrue(r["scan_coverage_gate"])
        self.assertEqual(r["metrics"]["complete"],60)
        self.assertEqual(cr.update(self.c,now=self.begin+shadow.DURATION+60),r)

    def test_checkpoint_mismatch_fails_without_new_state(self):
        self.qualify()
        with self.j.db:self.j.db.execute("UPDATE events SET payload='{}' WHERE seq=?",(self.source["source_end_seq"],))
        with self.assertRaisesRegex(ValueError,"stale or incompatible"):
            cr.start(self.c,now=self.begin)
        self.assertFalse((self.work/cr.STATE).exists())

    def test_daily_reuses_saved_review_and_api_no_private_evidence(self):
        (self.work/review.REPORT_FILE).write_text(json.dumps(self.source))
        self.assertEqual(cr.daily(self.c,now=self.begin)["status"],cr.PASS)
        cr.start(self.c,now=self.begin)
        self.assertEqual(cr.daily(self.c,now=self.begin)["status"],"context_forward_in_progress_or_unavailable")
        with ThreadingHTTPServer(("127.0.0.1",0),handler(self.db,"X",production_dir=self.work)) as server:
            t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/context-research") as response:
                    r=json.load(response)
                self.assertFalse(r["execution_enabled"])
                self.assertNotIn("evidence",r["qualification"])
                self.assertNotIn("source_path",r["qualification"])
                self.assertEqual(r["forward"]["status"],"collecting")
            finally:server.shutdown();t.join()

    def test_tampered_qualification_unavailable(self):
        self.qualify();p=self.work/cr.REPORT
        r=json.loads(p.read_text());r["holdout"]["selected_complete"]=999;p.write_text(json.dumps(r))
        self.assertEqual(cr.read_report(self.work,"X")["qualification"]["status"],"unavailable")
