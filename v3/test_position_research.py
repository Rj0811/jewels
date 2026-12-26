import json
import tempfile
import threading
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

import adaptive_shadow as shadow
import discovery_exit_replay as ex
import opportunity_review as review
import position_research as pr
from api import handler
from journal import Journal
from structure_analytics import outcome
from test_adaptive_qualification import fixture


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.j=Journal(":memory:");self.addCleanup(self.j.close)
        self.t=review.midnight("2026-12-26")+600

    def add(self,k,t,p,ets=None):
        return self.j.append("X",k,t if ets is None else ets,p,observed_ts=t)

    def quotes(self,values,side="BUY"):
        sign=1 if side=="BUY" else -1
        p=dict(side=side,stop_reference=100-4*sign,target_reference=100+10*sign)
        seq=self.add("structure_candidate",self.t,p)
        for offset,price in values:
            q=dict(bid=price,ask=round(price+.1,6)) if sign==1 else dict(bid=round(price-.1,6),ask=price)
            if offset==1:q=dict(bid=99.9,ask=100) if sign==1 else dict(bid=100,ask=100.1)
            self.add("quote",self.t+offset,q)
        return p,seq

    def replay(self,p,seq,names=tuple(ex.POLICIES),cost=0):
        return ex.replay(self.j.db,"X",seq,self.t,p,self.t+review.PURGE_SECONDS,cost,.1,names,
            through_seq=self.j.db.execute("SELECT MAX(seq) FROM events").fetchone()[0])

    def test_partial_then_breakeven_real_quote_cost(self):
        p,seq=self.quotes([(1,100),(2,104),(3,100),(4,96)])
        r=self.replay(p,seq,cost=.2)
        self.assertAlmostEqual(r[ex.BASELINE]["net_r"],-1)
        self.assertAlmostEqual(r["half_at_1r"]["net_r"],-.2/4.2)
        self.assertAlmostEqual(r["half_1r_breakeven"]["net_r"],1.8/4.2)
        self.assertTrue(r["half_1r_breakeven"]["partial"])
        self.assertEqual(r["half_1r_breakeven"]["exit_ts"],self.t+3)
        self.assertEqual(r["breakeven_at_1r"]["ratchets"],1)
        self.assertEqual(len({(x["entry"],x["entry_ts"],x["risk"]) for x in r.values()}),1)

    def test_sell_mirror_uses_ask_exit(self):
        p,seq=self.quotes([(1,100),(2,96),(3,100),(4,104)],"SELL")
        r=self.replay(p,seq)
        self.assertEqual(r[ex.BASELINE]["net_r"],-1)
        self.assertEqual(r["half_1r_breakeven"]["net_r"],.5)

    def test_terminal_wins_over_partial_and_jump_uses_quote(self):
        p,seq=self.quotes([(1,100),(2,111)])
        r=self.replay(p,seq)
        self.assertEqual(r["half_at_1r"]["net_r"],2.75)
        self.assertFalse(r["half_at_1r"]["partial"])
        self.assertEqual(r["half_1r_trail_runner_2r"]["net_r"],2.75)

    def test_gap_after_managed_exit_is_not_complete_pair(self):
        p,seq=self.quotes([(1,100),(2,104),(3,100),(12,110)])
        r=self.replay(p,seq)
        self.assertEqual(r[ex.BASELINE]["status"],"censored")
        self.assertEqual(r["half_1r_breakeven"]["status"],"stop")
        result=pr.evaluate(dict(rows=[dict(ts=self.t,outcomes=r)]),"half_1r_breakeven")
        self.assertEqual(result["pairs"],0)
        self.assertIsNone(result["paired_delta_r"])
        self.assertFalse(result["passes"])

    def test_swing_only_confirmed_received_bars(self):
        lows=[103,103,102,103,104,104]
        for i,lo in enumerate(lows):
            ets=self.t-(6-i)*60
            self.add("bar",ets+60,dict(interval=60,open=lo+.4,high=lo+1,low=lo,close=lo+.5),ets)
        p,seq=self.quotes([(1,100),(2,104),(3,101.8),(4,110)])
        r=self.replay(p,seq)
        self.assertEqual(r["confirmed_swing_after_1r"]["status"],"stop")
        self.assertEqual(r["confirmed_swing_after_1r"]["exit_ts"],self.t+3)
        self.assertAlmostEqual(r["confirmed_swing_after_1r"]["net_r"],.45)
        self.assertEqual(r[ex.BASELINE]["status"],"target")

    def test_runner_target_cap_and_profit_giveback(self):
        p,seq=self.quotes([(1,100),(2,104),(3,108),(4,110)])
        r=self.replay(p,seq)
        self.assertEqual(r["half_1r_trail_runner_2r"]["exit_ts"],self.t+3)
        self.assertEqual(r["half_1r_trail_runner_2r"]["net_r"],1.5)
        self.assertEqual(r[ex.BASELINE]["net_r"],2.5)
        m=pr.evaluate(dict(rows=[dict(ts=self.t,outcomes=r)]),"half_1r_trail_runner_2r")
        self.assertEqual(m["early_exit_underperformed"],1)
        self.assertEqual(m["partial_count"],1)
        self.assertFalse(m["passes"])


class PositionResearchTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);self.db=self.root/"recording.sqlite";self.work=self.root/"ops";self.work.mkdir()
        self.c=dict(symbol="X",work_dir=self.work,recording=dict(db=self.db,tick=.1,cost_points=0))
        self.j=Journal(self.db);self.addCleanup(self.j.close)
        self.begin=review.midnight("2026-12-26")
        self.source=fixture()
        for part in self.source["partitions"].values():
            rows=[]
            for day in range(3):
                for i in range(20):
                    t=part["start"]+day*86400+60+i*3720
                    rows.append(self.record(t,reversal=i<11))
            actual=[]
            for row in rows:
                r=outcome(self.j.db,"X",row["seq"],row["recorded_ts"],row["candidate"],part["end"],0)
                actual.append(dict(row,**r))
            part.update(rows=actual,**review.summarize(actual))
        self.add("quote",self.begin,dict(bid=99.9,ask=100))
        self.source["source_end_seq"]=self.j.db.execute("SELECT MAX(seq) FROM events").fetchone()[0]

    def add(self,k,t,p):
        return self.j.append("X",k,t,p,observed_ts=t)

    def candidate(self,t):
        return dict(model="structure_continuation",side="BUY",trigger_ts=t,observed_ts=t,
            entry_reference=100,stop_reference=96,target_reference=110,estimated_net_rr=2.5,cost_points=0,
            raid=None,version=shadow.VERSION,executable=False,execution_enabled=False,live_probability=None)

    def record(self,t,reversal=True):
        p=self.candidate(t);seq=self.add("structure_candidate",t,p)
        self.add("quote",t+1,dict(bid=99.9,ask=100));self.add("quote",t+2,dict(bid=104,ask=104.1))
        if reversal:
            self.add("quote",t+3,dict(bid=100,ask=100.1));self.add("quote",t+4,dict(bid=96,ask=96.1))
        else:self.add("quote",t+3,dict(bid=110,ask=110.1))
        return dict(source="discovery",seq=seq,recorded_ts=t,candidate=p,context={},comparison="no_candidate_at_snapshot",
                    original_reasons=["test"],later_match="no_later_same_side_record_in_window")

    def scan(self,t):
        return dict(trigger_ts=t,observed_ts=t,version=shadow.VERSION,reasons=[],candidate_count=0,
                    execution_enabled=False,live_probability=None)

    def qualify(self):return pr.publish(self.c,self.source)

    def test_real_matched_historical_selects_one_holdout(self):
        q=self.qualify()
        self.assertEqual(q["status"],pr.PASS)
        self.assertEqual(q["holdout"]["policy"],q["selected_policy"])
        self.assertEqual(q["holdout"]["pairs"],60)
        self.assertEqual(len(q["development"]),6)
        self.assertGreater(q["holdout"]["stressed_delta_r"],.02)
        self.assertFalse(q["automatic_promotion"])
        self.assertEqual(pr.publish(self.c,self.source),q)
        self.assertEqual(set(q["evidence"]["holdout"]["rows"][0]["outcomes"]),{ex.BASELINE,q["selected_policy"]})

    def test_baseline_mismatch_rejected(self):
        r=self.source["partitions"]["development"]["rows"][0]
        r["exit_price"]=95;r["net_points"]=-5
        part=self.source["partitions"]["development"];part.update(review.summarize(part["rows"]))
        with self.assertRaisesRegex(ValueError,"fixed replay differs"):
            self.qualify()
        self.assertFalse((self.work/pr.REPORT).exists())

    def test_no_holdout_reuse(self):
        self.qualify()
        self.source["extra_metadata"]="different local artifact"
        with self.assertRaisesRegex(ValueError,"reserved"):self.qualify()

    def test_independent_forward_and_pending(self):
        q=self.qualify();a=pr.start(self.c,now=self.begin)
        self.assertEqual(a["status"],"collecting")
        self.assertEqual(a["selected_policy"],q["selected_policy"])
        self.assertFalse((self.work/shadow.STATE_FILE).exists())
        t=self.begin+60;self.record(t)
        # Scan precedes next quote timestamps in normal recorder; append an
        # independently timed scan at the next minute, not a backfill.
        self.add("structure_scan",t+60,self.scan(t+60))
        r=pr.update(self.c,now=t+60)
        self.assertEqual(r["pending"],1);self.assertEqual(r["metrics"]["pairs"],0)
        r=pr.update(self.c,now=t+review.PURGE_SECONDS)
        self.assertEqual(r["metrics"]["pairs"],1)
        self.assertEqual(r["pending"],0)
        self.assertEqual(r["status"],"collecting")
        self.assertFalse((self.work/"strategy-governance.json").exists())

    def test_full_forward_window(self):
        self.qualify();pr.start(self.c,now=self.begin)
        records=[];opps={day*1440+1+i*62:i<11 for day in range(3) for i in range(20)}
        for m in range(1,11*1440):
            t=self.begin+m*60
            if m in opps:records.append(("structure_candidate",t,t,json.dumps(self.candidate(t))))
            records.append(("structure_scan",t,t,json.dumps(self.scan(t))))
            if m in opps:
                path=[(1,99.9,100),(2,104,104.1)]
                path+= [(3,100,100.1),(4,96,96.1)] if opps[m] else [(3,110,110.1)]
                records.extend(("quote",t+i,t+i,json.dumps(dict(bid=b,ask=a))) for i,b,a in path)
        with self.j.db:self.j.db.executemany("INSERT INTO events(symbol,kind,exchange_ts,observed_ts,payload) VALUES('X',?,?,?,?)",records)
        self.assertEqual(pr.update(self.c,now=self.begin+12*86400)["status"],"collecting")
        r=pr.update(self.c,now=self.begin+shadow.DURATION)
        self.assertEqual(r["status"],pr.FORWARD_PASS)
        self.assertEqual(r["metrics"]["pairs"],60)
        self.assertFalse(r["execution_enabled"])
        self.assertEqual(pr.update(self.c,now=self.begin+shadow.DURATION+60),r)

    def test_api_and_tamper_rejected(self):
        self.qualify();pr.start(self.c,now=self.begin)
        with ThreadingHTTPServer(("127.0.0.1",0),handler(self.db,"X",production_dir=self.work)) as server:
            t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/position-research") as res:r=json.load(res)
                self.assertFalse(r["execution_enabled"]);self.assertNotIn("evidence",r["qualification"])
                self.assertNotIn("source_path",r["qualification"])
            finally:server.shutdown();t.join()
        path=self.work/pr.REPORT;q=json.loads(path.read_text());q["holdout"]["pairs"]=999;path.write_text(json.dumps(q))
        self.assertEqual(pr.read_report(self.work,"X")["qualification"]["status"],"unavailable")
