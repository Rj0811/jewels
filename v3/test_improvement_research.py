import json
import tempfile
import unittest
import threading
from http.server import ThreadingHTTPServer
from urllib.request import urlopen
from api import handler
from pathlib import Path

import adaptive_shadow as sh
import improvement_research as ir
import market_context as mc
import opportunity_review as op
from journal import Journal
from test_context_research import attach


class HypothesisTests(unittest.TestCase):
    def test_unknown_retains_baseline(self):
        r=dict(ts=op.midnight("2026-12-24"),seq=1,model="structure_continuation",
            side="BUY",context=None,status="stop",net_r=-1)
        self.assertIsNone(ir.condition(r,"avoid_opposed_depth"))
        m=ir.compare([r],"avoid_opposed_depth")
        self.assertEqual(m["selected_complete"],1)
        self.assertEqual(m["excluded_complete"],0)
        self.assertEqual(m["paired_mean_delta_r"],0)
        self.assertFalse(m["passes"])

    def test_unknown_in_other_model_is_not_excluded(self):
        r=dict(model="liquidity_raid_reversal",side="SELL",context=None)
        self.assertIs(ir.condition(r,"continuation_avoid_opposed_higher_bias"),False)

    def test_model_specific_known_fraction_is_not_diluted(self):
        t=op.midnight("2026-12-24")
        rows=[dict(ts=t+i*3720,seq=i+1,model="liquidity_raid_reversal",side="BUY",
            context=None,status="target",net_r=2.5) for i in range(30)]
        rows.append(dict(ts=t+31*3720,seq=31,model="structure_continuation",side="BUY",context=None,status="stop",net_r=-1))
        m=ir.compare(rows,"continuation_avoid_opposed_higher_bias")
        self.assertEqual(m["applicable_count"],1);self.assertEqual(m["known_fraction"],0)
        self.assertFalse(m["gates"]["known_context"])

    def test_fixed_calendar_blocks_nonoverlapping(self):
        t=op.midnight("2026-12-26")
        a,b=ir.window(t);c,d=ir.window(t+14*86400)
        self.assertEqual(b,c);self.assertEqual(op.midnight(b)-op.midnight(a),14*86400)
        self.assertEqual(ir.window(t+1),ir.window(t))


class CampaignTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        root=Path(tmp.name);self.work=root/"ops";self.db=root/"recording.sqlite"
        self.c=dict(symbol="X",work_dir=self.work,recording=dict(db=self.db,tick=.1,cost_points=0))
        self.j=Journal(self.db);self.addCleanup(self.j.close)
        a,b=ir.window(op.midnight("2026-12-26"))
        self.lo,self.hi=map(op.midnight,(a,b))

    def add(self,k,t,p):return self.j.append("X",k,t,p,observed_ts=t)

    def candidate(self,t,aligned):
        return attach(dict(model="structure_continuation",side="BUY",trigger_ts=t,observed_ts=t,
            entry_reference=100,stop_reference=96,target_reference=110,estimated_net_rr=2.5,
            cost_points=0,raid=None,version=sh.VERSION,executable=False,execution_enabled=False,live_probability=None),t,aligned)

    def populate(self,start,*,reverse_second=False,legacy=False,midpoint_cross=False):
        base=int(start)//60*60
        opps={d*1440+1+i*62:(i<10,d>=7) for d in (0,1,2,7,8,9) for i in range(20)}
        if midpoint_cross:opps[7*1440-1]=(True,False)
        records=[]
        for m in range(1,14*1440):
            t=base+m*60
            if m in opps:
                aligned,second=opps[m];p=self.candidate(t,aligned)
                if legacy:p.pop("market_context")
                records.append(("structure_candidate",t,t,json.dumps(p)))
            records.append(("structure_scan",t,t,json.dumps(dict(trigger_ts=t,observed_ts=t,version=sh.VERSION,
                reasons=[],candidate_count=int(m in opps),execution_enabled=False,live_probability=None))))
            if m in opps:
                aligned,second=opps[m];winner=aligned if not (reverse_second and second) else not aligned
                records.append(("quote",t+1,t+1,json.dumps(dict(bid=99.9,ask=100))))
                records.append(("quote",t+2,t+2,json.dumps(dict(bid=110 if winner else 96,ask=110.1 if winner else 96.1))))
        with self.j.db:self.j.db.executemany("INSERT INTO events(symbol,kind,exchange_ts,observed_ts,payload) VALUES('X',?,?,?,?)",records)

    def train(self,legacy=False):
        self.add("quote",self.lo-1,dict(bid=99.9,ask=100))
        self.populate(self.lo,legacy=legacy)
        self.add("quote",self.hi+1,dict(bid=99.9,ask=100))
        return ir.propose(self.c,now=self.hi+1)

    def test_wait_for_complete_calendar_span(self):
        self.add("quote",self.hi+1,dict(bid=99.9,ask=100))
        self.assertEqual(ir.propose(self.c,now=self.hi+1)["status"],"waiting_for_full_development_span")
        self.assertFalse((self.work/ir.REPORT).exists())

    def test_development_selection_frozen_and_two_week_pass(self):
        q=self.train();self.assertEqual(q["status"],ir.PASS,q)
        self.assertEqual(q,ir.propose(self.c,now=self.hi+1))
        policy=q["selected_policy"];self.assertEqual(q["comparisons"][policy]["excluded_complete"],60)
        self.assertEqual(q["comparisons"][policy]["excluded_mean_r"],-1)
        self.assertEqual(q["comparisons"][policy]["selected_complete"],60)
        start=ir.start(self.c,now=self.hi+1)
        self.assertEqual(start["selected_policy"],policy);self.assertEqual(start["status"],"collecting")
        self.assertFalse((self.work/"strategy-governance.json").exists())
        self.populate(start["start"])
        # New recorder data beyond the as-of check does not invalidate it.
        self.add("quote",start["end"]+.1,dict(bid=99.9,ask=100))
        r=ir.update(self.c,now=start["end"])
        self.assertEqual(r["status"],ir.FORWARD_PASS,r)
        self.assertEqual([x["metrics"]["selected_complete"] for x in r["folds"]],[30,30])
        self.assertEqual([x["metrics"]["excluded_complete"] for x in r["folds"]],[30,30])
        self.assertFalse(r["automatic_promotion"]);self.assertFalse(r["execution_enabled"])
        self.assertEqual(ir.read_report(self.work,"X")["forward"],r)
        with ThreadingHTTPServer(("127.0.0.1",0),handler(self.db,"X",production_dir=self.work)) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/improvement-research") as response:out=json.load(response)
                self.assertEqual(out["forward"],r);self.assertNotIn("collector",out["proposal"])
                self.assertFalse(out["execution_enabled"])
            finally:server.shutdown();thread.join()
        self.assertEqual(ir.start(self.c,now=start["end"]+.1),r)
        self.assertEqual(ir.propose(self.c,now=start["end"]+.1)["status"],"waiting_for_disjoint_development")

    def test_second_fold_failure_never_reselects(self):
        q=self.train();s=ir.start(self.c,now=self.hi+1)
        self.populate(s["start"],reverse_second=True)
        r=ir.update(self.c,now=s["end"])
        self.assertEqual(r["status"],"completed_rejected")
        self.assertEqual(r["selected_policy"],q["selected_policy"])
        self.assertTrue(r["folds"][0]["passes"])
        self.assertFalse(r["folds"][1]["passes"])

    def test_midpoint_purges_reserved_opportunity_without_replacement(self):
        self.train();s=ir.start(self.c,now=self.hi+1)
        self.populate(s["start"],midpoint_cross=True)
        r=ir.update(self.c,now=s["end"])
        self.assertEqual(r["midpoint_purged"],1)
        self.assertEqual(r["folds"][1]["metrics"]["selected_complete"],29)
        self.assertEqual(r["status"],"completed_rejected")

    def test_legacy_context_cannot_propose(self):
        q=self.train(legacy=True)
        self.assertEqual(q["status"],"no_development_proposal")
        self.assertIsNone(q["selected_policy"])
        with self.assertRaisesRegex(ValueError,"no eligible"):ir.start(self.c,now=self.hi+1)

    def test_source_checkpoint_tamper_fails(self):
        q=self.train();s=ir.start(self.c,now=self.hi+1)
        raw=json.loads((self.work/ir.STATE).read_text())
        seq=raw["proposal"]["collector"]["cursor"]
        self.j.db.execute("UPDATE events SET payload='{}' WHERE seq=?",(seq,));self.j.db.commit()
        with self.assertRaisesRegex(ValueError,"checkpoint changed"):ir.update(self.c,now=self.hi+2)

    def test_tampered_selection_and_flags_unavailable(self):
        self.train();p=self.work/ir.REPORT;r=json.loads(p.read_text())
        r["selected_policy"]="avoid_choppy_regime";p.write_text(json.dumps(r))
        self.assertEqual(ir.read_report(self.work,"X")["proposal"]["status"],"unavailable")

    def test_unsafe_output(self):
        self.work.mkdir();(self.work/ir.REPORT).hardlink_to(self.db)
        with self.assertRaisesRegex(ValueError,"unsafe"):ir.propose(self.c,now=self.hi+1)


if __name__=="__main__":unittest.main()
