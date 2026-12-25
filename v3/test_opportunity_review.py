import json
import random
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

from api import handler
from journal import Journal
from opportunity_review import (MODE, REPORT_FILE, compare_decision, midnight, quote_at, review, read_report)
from regime import Bar
from structure_discovery import aggregate


class OpportunityReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/"recording.sqlite"
        self.j=Journal(self.path)
        self.addCleanup(self.j.close)
        self.start=midnight("2026-12-23")
        self.cut=midnight("2026-12-24")
        self.end=midnight("2026-12-25")
        self.settings=dict(start_date="2026-12-23",cutoff_date="2026-12-24",end_date="2026-12-25",now=self.end)

    def add(self,kind,ts,p,exchange=None,symbol="X"):
        return self.j.append(symbol,kind,ts if exchange is None else exchange,p,observed_ts=ts)

    def original(self,ts,side="BUY",model="trend"):
        sign=1 if side=="BUY" else -1
        return dict(model=model,side=side,trigger_ts=ts-1,observed_ts=ts,
                    entry_reference=100,stop_reference=100-4*sign,target_reference=100+12*sign,executable=False)

    def intelligence(self,ts,c=None,reasons=None):
        return self.add("intelligence",ts,dict(candidate=c,reasons=reasons or ["orderflow not confirmed"],
                    facts=dict(regime="balanced",volatility="compression",structure_bias="bearish",readiness={"depth":False})))

    def seeded_setup(self,base,result="target",decision="absent"):
        rng=random.Random(3); bars=[]; price=100
        for i in range(232):
            move=rng.choice([-2,-1,-.5,-.2,.2,.5,1,2])
            if i%53 in range(35,43):
                move*=3
            close=round(max(20,price+move),1)
            bars.append(Bar(base+i*60,price,round(max(price,close)+rng.choice([.1,.2,.5]),1),
                            round(min(price,close)-rng.choice([.1,.2,.5]),1),close))
            price=close
        ts=bars[-1].ts+60
        self.add("feed_reset",base,{"reason":"session_start"})
        for bs,interval in ((bars,60),(aggregate(bars,60,300,ts),300)):
            for b in bs:
                self.add("bar",ts,dict(interval=interval,open=b.open,high=b.high,low=b.low,close=b.close),b.ts)
        self.add("quote",ts,dict(bid=price-.02,ask=price+.02))
        c=None if decision=="absent" else self.original(ts,side=decision)
        if c:
            self.add("candidate",ts,c)
        self.intelligence(ts,c)
        self.add("quote",ts+1,dict(bid=price-.02,ask=price+.02))
        if result=="target":
            self.add("quote",ts+2,dict(bid=95.1,ask=95.2))
        elif result=="stop":
            self.add("quote",ts+2,dict(bid=100.4,ask=100.5))
        elif result=="reset":
            self.add("feed_reset",ts+2,{"reason":"feed_interrupted"})
            self.add("quote",ts+3,dict(bid=95.1,ask=95.2))
        return ts

    def report(self,**kwargs):
        return review(self.path,"X",.1,**dict(self.settings,**kwargs))

    def test_historical_real_scan_and_holdout_separation(self):
        a=self.seeded_setup(self.start)
        b=self.seeded_setup(self.cut,result="stop")
        before=self.path.read_bytes()
        r=self.report()
        self.assertEqual(r["coverage"]["closed_bar_scans"],2)
        dev,hold=r["partitions"]["development"],r["partitions"]["holdout"]
        self.assertEqual(dev["absent_at_decision"]["profitable"],1)
        self.assertEqual(hold["absent_at_decision"]["losses"],1)
        self.assertEqual(dev["rows"][0]["candidate"]["model"],"consolidation_raid_reversal")
        self.assertEqual(dev["rows"][0]["recorded_ts"],a)
        self.assertEqual(hold["rows"][0]["recorded_ts"],b)
        self.assertEqual(hold["rows"][0]["loss_path"],"stop_before_1R_favorable")
        self.assertEqual(dev["original_rejection_reasons"]["orderflow not confirmed"]["profitable"],1)
        self.assertEqual(dev["policy_comparison"]["raid_reversal_only"]["complete"],1)
        self.assertEqual(self.path.read_bytes(),before)
        self.assertFalse(r["execution_enabled"])
        self.assertIsNone(r["live_probability"])

    def test_original_loss_context_and_rebased_replay(self):
        ts=self.start+100
        p=self.original(ts)
        self.add("candidate",ts,p)
        self.intelligence(ts,p)
        self.add("quote",ts+1,dict(bid=100,ask=101))
        self.add("quote",ts+2,dict(bid=96,ask=97))
        r=self.report()
        row=r["partitions"]["development"]["rows"][0]
        self.assertEqual(row["source"],"original")
        self.assertEqual(row["status"],"stop")
        self.assertEqual(row["context"]["regime"],"balanced")
        self.assertEqual(row["mae"],5)
        self.assertEqual(row["loss_path"],"stop_before_1R_favorable")
        self.assertEqual(r["partitions"]["development"]["loss_groups"]["original"]["regime"]["balanced"]["losses"],1)

    def test_comparison_categories(self):
        ts=self.start+100
        p=self.original(ts)
        self.assertEqual(compare_decision({"candidate":p},"BUY",ts,{})[0],"same_side_at_snapshot")
        self.assertEqual(compare_decision({"candidate":p},"SELL",ts,{})[0],"opposite_side_at_snapshot")
        self.assertEqual(compare_decision({"candidate":None},"BUY",ts,{"BUY":(ts-10,"a")})[0],"same_side_recent")
        self.assertEqual(compare_decision({"candidate":None},"BUY",ts,{"BUY":(ts-301,"a")})[0],"no_candidate_at_snapshot")
        self.assertEqual(compare_decision({},"BUY",ts,{})[0],"unknown_decision")

    def test_same_side_and_opposite_not_counted_as_absent(self):
        self.seeded_setup(self.start,decision="SELL")
        self.seeded_setup(self.cut,decision="BUY")
        r=self.report()
        for name,expected in (("development","same_side_at_snapshot"),("holdout","opposite_side_at_snapshot")):
            p=r["partitions"][name]
            self.assertEqual(p["absent_at_decision"]["total"],0)
            self.assertEqual(p["comparison"][expected]["total"],1)

    def test_reset_censors_and_later_target_not_counted(self):
        self.seeded_setup(self.start,result="reset")
        p=self.report()["partitions"]["development"]
        self.assertEqual(p["absent_at_decision"]["complete"],0)
        self.assertEqual(p["rows"][0]["reason"],"feed_reset")
        self.assertEqual(p["rows"][0]["later_match"],"window_truncated")

    def test_purge_applied_before_early_target(self):
        ts=self.cut-100
        p=self.original(ts)
        self.add("candidate",ts,p)
        self.intelligence(ts,p)
        self.add("quote",ts+1,dict(bid=99,ask=100))
        self.add("quote",ts+2,dict(bid=112,ask=113))
        part=self.report()["partitions"]["development"]
        self.assertEqual(part["rows"][0]["status"],"purged_boundary")
        self.assertEqual(part["original"]["complete"],0)

    def test_no_recorded_decisions_and_window_validation(self):
        r=self.report()
        self.assertEqual(r["status"],"no_recorded_decisions")
        self.assertEqual(r["coverage"]["closed_bar_scans"],0)
        with self.assertRaises(ValueError):
            self.report(cutoff_date="2026-12-23")
        with self.assertRaises(ValueError):
            self.report(now=self.end-1)

    def test_unclosed_candle_rejected(self):
        self.add("bar",self.start,dict(interval=60,open=100,high=101,low=99,close=100))
        with self.assertRaisesRegex(ValueError,"unclosed"):
            self.report()

    def test_saved_report_dashboard_and_inconsistent_totals(self):
        self.seeded_setup(self.start)
        report=self.report()
        output=self.root/REPORT_FILE
        output.write_text(json.dumps(report))
        self.assertEqual(read_report(self.root,"X")["status"],"evaluated")
        self.assertEqual(read_report(self.root,"Y")["status"],"unavailable")
        with ThreadingHTTPServer(("127.0.0.1",0),handler(self.path,"X",production_dir=self.root)) as server:
            t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/opportunity-review") as response:
                    data=json.load(response)
                self.assertEqual(data["mode"],MODE)
                self.assertEqual(data["partitions"]["development"]["displayed_rows"],1)
                with urlopen(f"http://127.0.0.1:{server.server_port}/dashboard.js") as response:
                    self.assertIn(b"/opportunity-review",response.read())
            finally:
                server.shutdown(); t.join()
        report["partitions"]["development"]["absent_at_decision"]["profitable"]=9
        output.write_text(json.dumps(report))
        self.assertEqual(read_report(self.root,"X")["status"],"unavailable")

    def test_quote_selection_cannot_use_later_receipt_even_same_timestamp(self):
        ts=self.start+100
        self.add("quote",ts-1,dict(bid=99,ask=100))
        seq=self.intelligence(ts)
        self.add("quote",ts,dict(bid=150,ask=151))
        q=quote_at(self.j.db,"X",seq,ts,0)
        self.assertEqual(q["bid"],99)
        self.assertEqual(q["quote_ts"],ts-1)

    def test_quote_gap_censors_discovery_before_later_target(self):
        ts=self.seeded_setup(self.start,result="none")
        self.add("quote",ts+8,dict(bid=95.1,ask=95.2))
        p=self.report()["partitions"]["development"]
        self.assertEqual(p["rows"][0]["reason"],"quote_gap")
        self.assertEqual(p["absent_at_decision"]["profitable"],0)

    def test_future_snapshot_does_not_change_earlier_decision(self):
        ts=self.seeded_setup(self.start)
        p=self.original(ts+3,side="SELL")
        self.add("candidate",ts+3,p)
        self.intelligence(ts+3,p)
        r=self.report()["partitions"]["development"]
        discovery=next(x for x in r["rows"] if x["source"]=="discovery")
        self.assertEqual(discovery["comparison"],"no_candidate_at_snapshot")
        self.assertEqual(discovery["later_match"],"later_same_side_recorded")
        self.assertEqual(discovery["later_match_delay_seconds"],3)
        self.assertEqual(r["absent_at_decision"]["profitable"],1)
