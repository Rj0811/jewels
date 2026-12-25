import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from journal import Journal
from paper_execution_review import review
from runtime import Runtime
from test_paper import ledger,candidate


class PaperExecutionReviewTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"paper.sqlite"

    def book(self,r,ts,bid=99,ask=100,qty=20):
        r.handle(dict(symbol="X",type="l2_orderbook",timestamp=ts,
                      buy=[dict(price=bid,size=qty)],sell=[dict(price=ask,size=qty)]),ts)

    def build(self,partial=False,halt=False,close=True):
        with Journal(self.path) as j:
            p=ledger(j)
            r=Runtime(j,"X",1,paper=p,stop=4,supervised=True)
            r.supervisor.start(100)
            self.book(r,100)
            r.pending_entry=(dict(candidate(),entry_queued_ts=100,entry_ready_ts=100.25),100.25)
            self.book(r,100.3)
            self.assertIsNotNone(p.position)
            self.book(r,101,112,113)
            self.book(r,101.5,112,113,qty=3 if partial else 20)
            if halt:
                r.supervisor.reset("interruption",101.6)
            elif partial and close:
                self.book(r,102,111,112)
            r.supervisor.heartbeat(103)
            if close:
                r.supervisor.finish(104)

    def test_reconciles_depth_and_partial_exit(self):
        self.build(partial=True)
        before=self.path.read_bytes()
        r=review(self.path,"X",now=105)
        self.assertEqual(r["issues"],[],r)
        self.assertEqual(r["status"],"waiting_for_evidence")
        self.assertEqual(r["counts"]["paper_partial_exit"],1)
        self.assertEqual(r["counts"]["paper_exit"],1)
        self.assertAlmostEqual(r["metrics"]["realized_net_account_units"],101.1)
        self.assertAlmostEqual(r["metrics"]["max_simulated_entry_wait_seconds"],.3)
        self.assertEqual(before,self.path.read_bytes())
        self.assertFalse(r["execution_enabled"])

    def test_halt_blocks(self):
        self.build(partial=True,halt=True)
        r=review(self.path,"X",now=105)
        self.assertEqual(r["status"],"blocked",r)
        self.assertIn("halted",r["issues"])

    def test_recovered_open_quantity(self):
        self.build(partial=True,close=False)
        r=review(self.path,"X",now=105)
        self.assertEqual(r["issues"],[],r)
        self.assertEqual(r["metrics"]["open_quantity"],6)
        self.assertIn("unresolved_position",r["missing_evidence"])

    def test_tampered_pnl_blocks(self):
        self.build()
        with Journal(self.path) as j:
            seq,raw=j.db.execute("SELECT seq,payload FROM events WHERE kind='paper_exit'").fetchone()
            p=json.loads(raw);p["net"]+=1
            with j.db:j.db.execute("UPDATE events SET payload=? WHERE seq=?",(json.dumps(p),seq))
        self.assertIn("realized P&L mismatch",review(self.path,"X",now=105)["issues"])

    def test_tampered_depth_blocks(self):
        self.build()
        with Journal(self.path) as j:
            with j.db:j.db.execute("UPDATE events SET payload=? WHERE kind='book' AND exchange_ts=100.3",(json.dumps(dict(buy=[dict(price=99,size=20)],sell=[dict(price=101,size=20)])),))
        self.assertIn("fill differs from source depth",review(self.path,"X",now=105)["issues"])

    def test_missing_and_empty(self):
        self.assertEqual(review(self.path,"X",now=105)["status"],"blocked")
        with Journal(self.path):pass
        r=review(self.path,"X",now=105)
        self.assertEqual(r["status"],"waiting_for_evidence")
        self.assertIn("supervised_session",r["missing_evidence"])

    def test_review_only_eligibility(self):
        self.build(partial=True)
        with patch("paper_execution_review.MIN_CLOSED",1):
            r=review(self.path,"X",now=105)
            self.assertEqual(r["status"],"manual_review_eligible",r)
            self.assertFalse(r["execution_enabled"])

    def test_missing_entry_timing_cannot_pass(self):
        self.build(partial=True)
        with Journal(self.path) as j:
            seq,raw=j.db.execute("SELECT seq,payload FROM events WHERE kind='paper_entry'").fetchone()
            p=json.loads(raw);p.pop("entry_ready_ts")
            with j.db:j.db.execute("UPDATE events SET payload=? WHERE seq=?",(json.dumps(p),seq))
        with patch("paper_execution_review.MIN_CLOSED",1):
            r=review(self.path,"X",now=105)
            self.assertEqual(r["status"],"waiting_for_evidence",r)
            self.assertIn("entry_queue_timing",r["missing_evidence"])

    def test_stale_supervisor_is_blocked(self):
        self.build(partial=True,close=False)
        self.assertIn("heartbeat_stale",review(self.path,"X",now=130)["issues"])
