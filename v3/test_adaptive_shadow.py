import copy
import json
import random
import tempfile
import threading
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

from adaptive_qualification import qualify, REPORT_FILE as QUAL_FILE
from adaptive_shadow import (DURATION, STATE_FILE, PASS, start, update, read_report, HISTORY_DIR)
from api import handler
from journal import Journal
from opportunity_review import midnight, PURGE_SECONDS
from structure_discovery import VERSION
from test_adaptive_qualification import fixture


class AdaptiveShadowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.db=self.root/"recording.sqlite"
        self.j=Journal(self.db)
        self.addCleanup(self.j.close)
        self.begin=midnight("2026-12-26")
        self.c=dict(symbol="X",work_dir=self.root,recording=dict(db=self.db,tick=.1,cost_points=0))
        self.q=qualify(fixture(),"X")
        self.save_q(self.q)
        for i in range(self.q["source_end_seq"]):
            self.add("quote",self.begin-1000+i,dict(bid=99.9,ask=100))

    def save_q(self,q):
        (self.root/QUAL_FILE).write_text(json.dumps(q),encoding="utf-8")

    def add(self,kind,t,p,ets=None,symbol="X"):
        return self.j.append(symbol,kind,t if ets is None else ets,p,observed_ts=t)

    def candidate_payload(self,t,raid=True,trigger=None,side="BUY"):
        return dict(model="liquidity_raid_reversal" if raid else "structure_continuation",
                    side=side,trigger_ts=t if trigger is None else trigger,observed_ts=t,
                    entry_reference=100,stop_reference=96 if side=="BUY" else 104,
                    target_reference=110 if side=="BUY" else 90,estimated_net_rr=2.5,cost_points=0,
                    raid={"ts":t-60} if raid else None,biases={"5m":"unknown","15m":"unknown"},
                    version=VERSION,executable=False,execution_enabled=False,live_probability=None)

    def scan_payload(self,t,trigger=None):
        return dict(trigger_ts=t if trigger is None else trigger,observed_ts=t,
                    version=VERSION,reasons=[],candidate_count=0,execution_enabled=False,live_probability=None)

    def candidate(self,t,raid=True,trigger=None,side="BUY"):
        p=self.candidate_payload(t,raid,trigger,side)
        return self.add("structure_candidate",t,p,p["trigger_ts"])

    def scan(self,t,trigger=None):
        p=self.scan_payload(t,trigger)
        return self.add("structure_scan",t,p,p["trigger_ts"])

    def trade_path(self,t,win=True):
        self.add("quote",t+1,dict(bid=99.9,ask=100))
        self.add("quote",t+2,dict(bid=110 if win else 96,ask=110.1 if win else 96.1))

    def activate(self):
        return start(self.c,now=self.begin)

    def test_start_locks_head_and_existing_records_excluded(self):
        self.candidate(self.begin-60)
        a=self.activate()
        self.assertEqual(a["start_seq"],self.j.db.execute("SELECT MAX(seq) FROM events").fetchone()[0])
        self.assertEqual(a["status"],"collecting")
        self.assertEqual(a["counts"]["total_candidates"],0)
        self.assertEqual(a["policy"],"raid_reversal_only")
        self.assertFalse(a["execution_enabled"])
        self.assertFalse(a["forward_passed"])
        self.assertIsNone(a["live_probability"])
        self.assertEqual(start(self.c,now=self.begin+1),a)

    def test_new_candidate_pending_then_resolved_at_fixed_deadline(self):
        self.activate()
        t=self.begin+60
        self.candidate(t);self.scan(t);self.trade_path(t)
        r=update(self.c,now=t+2)
        self.assertEqual(r["outcomes"],{"pending":1})
        self.assertEqual(r["metrics"]["complete"],0)
        r=update(self.c,now=t+PURGE_SECONDS)
        self.assertEqual(r["outcomes"],{"target":1})
        self.assertEqual(r["metrics"]["selected_complete"],1)
        self.assertEqual(r["metrics"]["selected_mean_r"],2.5)
        self.assertEqual(r["status"],"collecting")
        self.assertEqual(update(self.c,now=t+PURGE_SECONDS),r)

    def test_common_schedule_skipped_rule_still_reserves_window(self):
        self.activate()
        t=self.begin+60
        self.candidate(t,raid=False);self.scan(t);self.trade_path(t,False)
        self.candidate(t+60);self.scan(t+60);self.trade_path(t+60)
        t2=t+3660
        self.candidate(t2);self.scan(t2);self.trade_path(t2)
        r=update(self.c,now=t2+PURGE_SECONDS)
        self.assertEqual(r["counts"]["total_candidates"],3)
        self.assertEqual(r["counts"]["skipped_overlap"],1)
        self.assertEqual(r["metrics"]["complete"],2)
        self.assertEqual(r["metrics"]["selected_complete"],1)
        self.assertAlmostEqual(r["metrics"]["paired_mean_delta_r"],.5)

    def test_pre_activation_trigger_and_late_backfill_ignored(self):
        start(self.c,now=self.begin+30)
        self.candidate(self.begin+31,trigger=self.begin)
        self.scan(self.begin+31,trigger=self.begin)
        self.candidate(self.begin+60);self.scan(self.begin+60)
        r=update(self.c,now=self.begin+61)
        self.assertEqual(r["counts"]["pre_start_records"],2)
        self.assertEqual(r["counts"]["total_candidates"],1)
        self.assertEqual(r["scan_count"],1)

    def test_duplicate_and_other_symbol_not_counted(self):
        self.activate()
        t=self.begin+60
        self.candidate(t);self.candidate(t);self.scan(t);self.scan(t)
        self.add("structure_candidate",t,self.candidate_payload(t),symbol="Y")
        r=update(self.c,now=t+1)
        self.assertEqual(r["counts"]["duplicates"],2)
        self.assertEqual(r["counts"]["total_candidates"],1)
        self.assertEqual(r["scan_count"],1)

    def test_reset_and_gap_censor(self):
        self.activate()
        t=self.begin+60
        self.candidate(t);self.scan(t)
        self.add("quote",t+1,dict(bid=99.9,ask=100))
        self.add("feed_reset",t+2,{"reason":"interrupted"})
        self.add("quote",t+3,dict(bid=110,ask=111))
        t2=t+3660
        self.candidate(t2);self.scan(t2)
        self.add("quote",t2+1,dict(bid=99.9,ask=100))
        self.add("quote",t2+7,dict(bid=110,ask=111))
        r=update(self.c,now=t2+PURGE_SECONDS)
        self.assertEqual(r["counts"]["resets"],1)
        self.assertEqual(r["outcomes"],{"censored":2})
        self.assertEqual(r["metrics"]["complete"],0)

    def test_locked_qualification_and_cost_change(self):
        a=self.activate()
        self.save_q(qualify(fixture(holdout_reversal=True),"X"))
        r=update(self.c,now=self.begin+1)
        self.assertEqual(r["source_qualification_sha256"],a["source_qualification_sha256"])
        self.assertEqual(r["policy"],a["policy"])
        bad=copy.deepcopy(self.c)
        bad["recording"]["cost_points"]=.1
        with self.assertRaisesRegex(ValueError,"settings changed"):
            update(bad,now=self.begin+2)

    def test_checkpoint_change_and_invalid_record_fail_closed(self):
        self.activate()
        before=(self.root/STATE_FILE).read_bytes()
        t=self.begin+60
        p=self.candidate_payload(t)
        p["cost_points"]=1
        seq=self.add("structure_candidate",t,p)
        with self.assertRaisesRegex(ValueError,"frozen cost"):
            update(self.c,now=t+1)
        self.assertEqual((self.root/STATE_FILE).read_bytes(),before)
        self.j.db.execute("DELETE FROM events WHERE seq=?",(seq,))
        self.j.db.execute("UPDATE events SET payload='{}' WHERE seq=?",(self.q["source_end_seq"],))
        self.j.db.commit()
        with self.assertRaisesRegex(ValueError,"checkpoint changed"):
            update(self.c,now=t+1)
        self.assertEqual((self.root/STATE_FILE).read_bytes(),before)

    def test_fixed_end_purge_and_no_reopening(self):
        self.activate()
        t=self.begin+DURATION-PURGE_SECONDS+10
        t=(int(t)//60+1)*60
        self.candidate(t);self.scan(t);self.trade_path(t)
        r=update(self.c,now=self.begin+DURATION)
        self.assertEqual(r["counts"]["purged"],1)
        self.assertTrue(r["finalized"])
        self.assertEqual(r["status"],"completed_rejected")
        self.candidate(self.begin+DURATION+60)
        self.assertEqual(update(self.c,now=self.begin+DURATION+61),r)
        self.assertEqual(start(self.c,now=self.begin+DURATION+61),r)

    def full_campaign(self,coverage):
        self.activate()
        records=[]
        # Three days, 20 non-overlapping common opportunities per day.
        opportunities={day*1440+1+j*62:j<11 for day in range(3) for j in range(20)}
        for minute in range(1,14*1440):
            t=self.begin+minute*60
            if minute in opportunities:
                raid=opportunities[minute]
                records.append(("structure_candidate",t,t,json.dumps(self.candidate_payload(t,raid))))
            if minute in opportunities or (coverage and minute<11*1440):
                records.append(("structure_scan",t,t,json.dumps(self.scan_payload(t))))
            if minute in opportunities:
                records.append(("quote",t+1,t+1,json.dumps(dict(bid=99.9,ask=100))))
                price=110 if opportunities[minute] else 96
                records.append(("quote",t+2,t+2,json.dumps(dict(bid=price,ask=price+.1))))
        with self.j.db:
            self.j.db.executemany("INSERT INTO events(symbol,kind,exchange_ts,observed_ts,payload) VALUES('X',?,?,?,?)",records)
        return update(self.c,now=self.begin+DURATION)

    def test_full_campaign_pass_only_after_end(self):
        r=self.full_campaign(coverage=True)
        self.assertEqual(r["metrics"]["complete"],60)
        self.assertEqual(r["metrics"]["selected_complete"],33)
        self.assertTrue(r["metrics"]["passes"])
        self.assertTrue(r["scan_coverage_gate"])
        self.assertEqual(r["status"],PASS)
        self.assertTrue(r["forward_passed"])
        self.assertFalse(r["automatic_promotion"])

    def test_insufficient_scan_coverage_rejects_otherwise_passing(self):
        r=self.full_campaign(coverage=False)
        self.assertTrue(r["metrics"]["passes"])
        self.assertFalse(r["scan_coverage_gate"])
        self.assertFalse(r["forward_passed"])
        self.assertEqual(r["status"],"completed_rejected")

    def test_unqualified_cannot_start_and_api_read_only(self):
        self.save_q(qualify(fixture(days=1),"X"))
        with self.assertRaisesRegex(ValueError,"no historically qualified"):
            self.activate()
        self.save_q(self.q)
        r=self.activate()
        with ThreadingHTTPServer(("127.0.0.1",0),handler(self.db,"X",production_dir=self.root)) as server:
            t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/adaptive-shadow") as response:
                    data=json.load(response)
                self.assertEqual(data,r)
                self.assertNotIn("source",data)
                with urlopen(f"http://127.0.0.1:{server.server_port}/dashboard.js") as response:
                    self.assertIn(b"/adaptive-shadow",response.read())
            finally:
                server.shutdown();t.join()
        state=json.loads((self.root/STATE_FILE).read_text())
        state["automatic_promotion"]=True
        (self.root/STATE_FILE).write_text(json.dumps(state))
        self.assertEqual(read_report(self.root,"X")["status"],"unavailable")

    def test_live_recorder_output_ingested_without_reconstruction(self):
        from runtime import Runtime
        from regime import Bar
        from structure_discovery import aggregate
        self.activate()
        rng=random.Random(3)
        bars=[];price=100
        for i in range(232):
            move=rng.choice([-2,-1,-.5,-.2,.2,.5,1,2])
            if i%53 in range(35,43):
                move*=3
            close=round(max(20,price+move),1)
            bars.append(Bar(self.begin+i*60,price,round(max(price,close)+rng.choice([.1,.2,.5]),1),
                            round(min(price,close)-rng.choice([.1,.2,.5]),1),close))
            price=close
        t=bars[-1].ts+60
        rt=Runtime(self.j,"X",.1)
        rt.pipeline.bars[60].extend(bars)
        rt.pipeline.bars[300].extend(aggregate(bars,60,300,t))
        rt.pipeline.engine.quote(t,price-.02,price+.02)
        rt.record_structure(t)
        p=list(self.j.replay("X",kinds=("structure_candidate",)))[0]["payload"]
        self.assertEqual(p["side"],"SELL")
        self.add("quote",t+1,dict(bid=price-.02,ask=price+.02))
        self.add("quote",t+2,dict(bid=p["target_reference"]-.1,ask=p["target_reference"]))
        r=update(self.c,now=t+PURGE_SECONDS)
        self.assertEqual(r["outcomes"],{"target":1})
        self.assertEqual(r["eligible_scan_count"],1)
        self.assertIsNone(rt.pending_entry)

    def test_blocked_scan_not_counted_as_usable_and_conflicts_rejected(self):
        self.activate()
        t=self.begin+60
        p=self.scan_payload(t)
        p["reasons"]=["stale_or_wide_quote"]
        self.add("structure_scan",t,p)
        r=update(self.c,now=t+1)
        self.assertEqual(r["scan_count"],1)
        self.assertEqual(r["eligible_scan_count"],0)
        t+=60
        self.candidate(t)
        self.candidate(t,raid=False)
        with self.assertRaisesRegex(ValueError,"conflicting duplicate"):
            update(self.c,now=t+1)

    def test_new_qualification_after_terminal_archives_prior(self):
        self.activate()
        finished=update(self.c,now=self.begin+DURATION)
        self.save_q(qualify(fixture("2026-12-18"),"X"))
        nxt=start(self.c,now=self.begin+DURATION+60)
        self.assertNotEqual(nxt["campaign_id"],finished["campaign_id"])
        self.assertTrue((self.root/HISTORY_DIR/(finished["campaign_id"]+".json")).exists())
        update(self.c,now=nxt["end"])
        self.save_q(self.q)
        with self.assertRaisesRegex(ValueError,"already used"):
            start(self.c,now=nxt["end"]+60)
