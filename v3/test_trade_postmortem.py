import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import trade_postmortem as pm
import opportunity_review as op
from journal import Journal
from runtime import Runtime
from test_paper import ledger
from test_depth_research import book


class PostmortemTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);root=Path(tmp.name)
        self.rec=root/"recording.sqlite";self.paper=root/"paper.sqlite";self.work=root/"ops";self.work.mkdir()
        self.day="2026-12-24";self.t=op.midnight(self.day)+600;self.now=op.midnight("2026-12-25")+7200
        self.c=dict(symbol="X",work_dir=self.work,configuration_id="cfg",recording=dict(db=self.rec,cost_points=.1))
        self.j=Journal(self.rec);self.addCleanup(self.j.close)

    def candidate(self,t,side="BUY"):
        sign=1 if side=="BUY" else -1
        return dict(model="trend",side=side,trigger_ts=t-1,observed_ts=t,entry_reference=100,
            stop_reference=100-5*sign,target_reference=100+12*sign,facts={"regime":"balanced"})

    def add(self,j,k,t,p,ets=None):
        return j.append("X",k,t if ets is None else ets,p,observed_ts=t)

    def reference(self,t,*,kind="candidate",side="BUY",reset=False):
        p=self.candidate(t,side);self.add(self.j,kind,t,p)
        if side=="BUY":self.add(self.j,"book",t+1,book(99,100))
        else:self.add(self.j,"book",t+1,book(100,101))
        if reset:self.add(self.j,"feed_reset",t+2,{})
        elif side=="BUY":self.add(self.j,"book",t+2,book(112,113))
        else:self.add(self.j,"book",t+2,book(87,88))
        return p

    def build_paper(self,*,candidate=True,duplicate=False,tamper=False):
        self.c["paper"]=dict(db=self.paper)
        t=self.t
        with Journal(self.paper) as j:
            p=ledger(j);r=Runtime(j,"X",1,paper=p,stop=4,supervised=True)
            def snap(offset,bid=99,ask=100,qty=20):
                ts=t+offset;r.handle(dict(symbol="X",type="l2_orderbook",timestamp=ts,
                    **book(bid,ask,qty,qty)),ts)
            r.supervisor.start(t);snap(0)
            signal=self.candidate(t)
            if candidate:self.add(j,"candidate",t,signal,signal["trigger_ts"])
            if duplicate:self.add(j,"candidate",t,signal,signal["trigger_ts"])
            r.pending_entry=(dict(signal,entry_queued_ts=t,entry_ready_ts=t+.25),t+.25);snap(.3)
            self.assertIsNotNone(p.position)
            snap(1,112,113);snap(1.5,112,113,3);snap(2,111,112)
            self.assertIsNone(p.position)
            # Risk gate denies this next opportunity, although its quote
            # counterfactual is positive; never label the denial a mistake.
            snap(3);s=self.candidate(t+3);self.add(j,"candidate",t+3,s,s["trigger_ts"])
            r.pending_entry=(dict(s,entry_queued_ts=t+3,entry_ready_ts=t+3.25),t+3.25);snap(3.3)
            self.assertIsNone(p.position);snap(4,112,113)
            snap(5);s=self.candidate(t+5);self.add(j,"candidate",t+5,s,s["trigger_ts"])
            snap(5.3);snap(6,112,113)
            r.supervisor.finish(t+7)
            if tamper:
                q,raw=j.db.execute("SELECT seq,payload FROM events WHERE kind='paper_exit'").fetchone()
                x=json.loads(raw);x["net"]+=100
                j.db.execute("UPDATE events SET payload=? WHERE seq=?",(json.dumps(x),q));j.db.commit()

    def run_report(self):return pm.check(self.c,now=self.now)

    def test_research_only_with_censored_and_sell(self):
        self.reference(self.t);self.reference(self.t+20,kind="structure_candidate",side="SELL")
        self.reference(self.t+40,reset=True)
        before=self.rec.read_bytes()
        r=self.run_report();a=r["sources"]["recording"]["daily"]
        self.assertFalse(r["paper_configured"]);self.assertEqual(a["reference_complete"],2)
        self.assertEqual(a["reference_positive"],2);self.assertEqual(a["paper_closed"],0)
        self.assertNotIn("positive_reference_no_recorded_attempt",a["observations"])
        self.assertEqual(a["observations"]["counterfactual_censored"],1)
        self.assertEqual(before,self.rec.read_bytes())

    def test_paired_calibration_risk_denial_and_no_attempt(self):
        self.reference(self.t);self.build_paper()
        before=self.paper.read_bytes();r=self.run_report();s=r["sources"]["paper"];a=s["daily"]
        self.assertTrue(s["ledger_integrity_verified"],s["ledger_issues"])
        self.assertEqual(a["candidates"],3);self.assertEqual(a["comparable_pairs"],1)
        self.assertEqual(a["paper_closed"],1);self.assertEqual(a["paper_statuses"]["risk_denied"],1)
        self.assertEqual(a["observations"]["positive_reference_risk_denied"],1)
        self.assertEqual(a["observations"]["positive_reference_no_recorded_attempt"],1)
        self.assertLess(a["mean_paper_minus_reference_points"],0)
        self.assertGreater(a["mean_adverse_exit_difference_points"],0)
        self.assertEqual(a["mean_adverse_entry_difference_points"],0)
        self.assertEqual(s["unlinked_paper_entries"],0)
        self.assertEqual(a["complete_paper_excursions"],1)
        self.assertEqual(a["mean_paper_mfe_points"],12)
        self.assertEqual(a["mean_paper_mae_points"],1)
        self.assertGreater(a["mean_peak_to_weighted_exit_points"],0)
        self.assertEqual(before,self.paper.read_bytes())
        self.assertFalse(r["execution_enabled"])

    def test_tampered_pnl_prevents_comparison(self):
        self.build_paper(tamper=True);r=self.run_report();s=r["sources"]["paper"]
        self.assertEqual(r["status"],"attention");self.assertFalse(s["ledger_integrity_verified"])
        self.assertEqual(s["daily"]["comparable_pairs"],0)
        self.assertIn("realized P&L mismatch",s["ledger_issues"])

    def test_unlinked_entry_is_not_guessed(self):
        self.build_paper(candidate=False);r=self.run_report();s=r["sources"]["paper"]
        self.assertEqual(s["unlinked_paper_entries"],1);self.assertEqual(s["daily"]["comparable_pairs"],0)

    def test_duplicate_not_paired(self):
        self.build_paper(duplicate=True);r=self.run_report();a=r["sources"]["paper"]["daily"]
        self.assertEqual(a["comparable_pairs"],0);self.assertEqual(a["duplicate_identity_records"],2)
        self.assertEqual(a["paper_statuses"]["ambiguous_candidate"],2)

    def test_mature_date_and_fixed_cutoff(self):
        self.reference(self.t)
        self.reference(op.midnight("2026-12-25")+7300)
        r=self.run_report()
        self.assertEqual(r["date"],self.day)
        self.assertEqual(r["sources"]["recording"]["weekly"]["candidates"],1)
        self.assertEqual(pm.bounds(op.midnight("2026-12-25")+60)[0],"2026-12-23")
        with self.assertRaises(ValueError):pm.check(self.c,now=self.now,day="2026-12-25")

    def test_historical_report_does_not_replace_latest(self):
        latest=self.run_report()
        earlier=pm.check(self.c,now=self.now,day="2026-12-23")
        self.assertEqual(earlier["date"],"2026-12-23")
        self.assertTrue((self.work/pm.DAYS/"2026-12-23.json").is_file())
        self.assertEqual(pm.read_report(self.work,"X","cfg",now=self.now),latest)

    def test_stale_configuration_and_flags(self):
        r=self.run_report()
        self.assertEqual(pm.read_report(self.work,"X","cfg",now=self.now),r)
        self.assertEqual(pm.read_report(self.work,"X","other",now=self.now)["status"],"configuration_mismatch")
        self.assertEqual(pm.read_report(self.work,"X","cfg",now=self.now+86400)["status"],"stale")
        r["execution_enabled"]=True;(self.work/pm.REPORT).write_text(json.dumps(r))
        self.assertEqual(pm.read_report(self.work,"X",now=self.now)["status"],"unavailable")

    def test_unsafe_output(self):
        (self.work/pm.REPORT).hardlink_to(self.rec)
        with self.assertRaisesRegex(ValueError,"unsafe"):self.run_report()

    def test_missing_paper_does_not_hide_recording(self):
        self.reference(self.t);self.c["paper"]=dict(db=self.paper)
        r=self.run_report();self.assertEqual(r["status"],"attention")
        self.assertEqual(r["sources"]["recording"]["daily"]["reference_complete"],1)
        self.assertEqual(r["sources"]["paper"]["status"],"unavailable")

    def test_scheduler_revisits_after_maturity(self):
        from automation import research_daily_needed
        from research_lifecycle import DAYS
        folder=self.work/DAYS;folder.mkdir();(folder/"2026-12-24.json").write_text("{}")
        early=op.midnight("2026-12-25")+60
        self.assertTrue(research_daily_needed(self.c,early))
        pm.check(self.c,now=early)
        self.assertFalse(research_daily_needed(self.c,early))
        self.assertTrue(research_daily_needed(self.c,self.now))
        pm.check(self.c,now=self.now)
        self.assertFalse(research_daily_needed(self.c,self.now))

    def test_capacity_is_explicit(self):
        self.reference(self.t);self.reference(self.t+10)
        with patch.object(pm,"MAX_CANDIDATES",1):
            r=self.run_report()
        self.assertEqual(r["sources"]["recording"]["status"],"unavailable")
        self.assertEqual(r["status"],"attention")


if __name__=="__main__":unittest.main()
