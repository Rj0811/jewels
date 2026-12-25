from contextlib import closing
import sqlite3
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest

from journal import Journal
from operational_reliability import run,inspect_connection
from test_paper import ledger
from runtime import Runtime


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.db=Path(t.name)/"market.sqlite"

    def market(self,j,t,trade=True,book=True):
        if trade:
            j.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)
        if book:
            j.append("X","book",t,dict(buy=[dict(price=99,size=1)],sell=[dict(price=100,size=1)]),observed_ts=t)

    def report(self,role="recording",start=100,end=130,**kw):
        return run(self.db,"X",start=start,end=end,role=role,now=200,**kw)

    def test_gap_reset_and_boundaries_never_filled(self):
        with Journal(self.db) as j:
            self.market(j,99)
            for t in (100,101,102,103):
                self.market(j,t)
            j.append("X","feed_reset",104,dict(reason="feed_interrupted"),observed_ts=104)
            for t in (105,106,107,120,121,130):
                self.market(j,t)
        before=self.db.read_bytes()
        r=self.report(trade_gap=5)
        self.assertEqual(r["observed_coverage"]["covered_seconds"],6)
        self.assertEqual(r["observed_coverage"]["uncovered_seconds"],24)
        self.assertEqual(r["observed_coverage"]["span_count"],3)
        self.assertEqual(r["streams"]["book"]["gaps"],1)
        self.assertEqual(r["counts"]["book"],9)
        self.assertEqual(r["profiling"]["rows_scanned"],19)
        self.assertFalse(r["process_uptime_verified"])
        self.assertFalse(r["completeness_verified"])
        self.assertEqual(self.db.read_bytes(),before)

    def test_empty_window_is_not_health_or_zero_performance(self):
        with Journal(self.db) as j:
            self.market(j,150)
        r=self.report()
        self.assertEqual(r["status"],"no_continuous_evidence")
        self.assertEqual(r["observed_coverage"]["coverage_fraction"],0)
        self.assertFalse(r["live_trading_ready"])

    def session(self,j,t):
        r=Runtime(j,"X",1,paper=ledger(j),stop=4,supervised=True)
        r.supervisor.start(t)
        return r.supervisor

    def interval(self,j,s,a,b):
        for t in range(a,b+1):
            self.market(j,t)
            s.last_book=(t,t)
            s.heartbeat(t)

    def test_flat_restart_does_not_invent_heartbeat_coverage(self):
        with Journal(self.db) as j:
            s=self.session(j,100)
            self.interval(j,s,100,110)
            s.finish(111)
            s=self.session(j,120)
            self.interval(j,s,120,130)
            s.finish(131)
        r=self.report("paper",end=132)
        self.assertEqual(r["observed_coverage"]["covered_seconds"],20)
        self.assertEqual(r["observed_coverage"]["span_count"],2)
        self.assertEqual(r["counts"]["clean_session_ends"],2)
        self.assertFalse(r["execution_enabled"])

    def test_window_context_and_stale_heartbeat(self):
        with Journal(self.db) as j:
            s=self.session(j,90)
            self.interval(j,s,90,110)
            # Continuous market observations after last heartbeat do not prove monitoring.
            for t in range(111,129):
                self.market(j,t)
        r=self.report("paper")
        self.assertEqual(r["observed_coverage"]["covered_seconds"],10)
        self.assertEqual(r["market_joint_coverage"]["covered_seconds"],28)
        self.assertEqual(r["heartbeat"]["observations"],2)

    def test_durable_halt_never_reclassified_as_observed_after_restart(self):
        with Journal(self.db) as j:
            s=self.session(j,90)
            s.halt("synthetic interruption",95)
            s.finish(96)
        with Journal(self.db) as j:
            s=self.session(j,100)
            self.interval(j,s,100,120)
            s.finish(121)
        r=self.report("paper")
        self.assertTrue(r["durable_halt_observed"])
        self.assertEqual(r["observed_coverage"]["covered_seconds"],0)
        self.assertEqual(r["counts"]["market_events_outside_supervision"],42)

    def test_halted_shutdown_without_marker_never_earns_coverage(self):
        from unittest.mock import patch
        with Journal(self.db) as j:
            s=self.session(j,90)
            with patch.object(s,"_write",side_effect=OSError("disk temporarily unavailable")):
                with self.assertRaises(OSError):s.halt("synthetic halt",95)
            s.finish(96)
        with Journal(self.db) as j:
            s=self.session(j,100)
            self.interval(j,s,100,120)
        r=self.report("paper")
        self.assertTrue(r["durable_halt_observed"])
        self.assertEqual(r["observed_coverage"]["covered_seconds"],0)
        self.assertEqual(r["market_joint_coverage"]["covered_seconds"],0)

    def test_reset_at_same_timestamp_keeps_spans_separate(self):
        with Journal(self.db) as j:
            self.market(j,100)
            self.market(j,101)
            j.append("X","feed_reset",101,dict(reason="feed_interrupted"),observed_ts=101)
            self.market(j,101)
            self.market(j,102)
        r=self.report()
        self.assertEqual(r["observed_coverage"]["covered_seconds"],2)
        self.assertEqual(r["observed_coverage"]["longest_continuous_seconds"],1)
        self.assertEqual(r["observed_coverage"]["span_count"],2)

    def test_pinned_wal_prefix_does_not_chase_live_writer(self):
        with Journal(self.db) as j:
            self.market(j,100)
            self.market(j,101)
            with closing(sqlite3.connect(self.db.resolve().as_uri()+"?mode=ro",uri=True)) as db:
                db.execute("BEGIN")
                db.execute("SELECT MAX(seq) FROM events").fetchone()
                self.market(j,102)
                r=inspect_connection(db,"X",start=100,end=110,role="recording",now=200)
            self.assertEqual(r["through_seq"],4)
            self.assertEqual(r["counts"]["book"],2)
            self.assertEqual(r["observed_coverage"]["covered_seconds"],1)
            self.assertEqual(self.report()["through_seq"],6)

    def test_abrupt_process_exit_recovers_exposure_without_synthetic_exit(self):
        # Spawn an actual child, bypass Python cleanup, then reopen its committed WAL.
        from release_validation import SYMBOL,paper_runtime,book
        from forward_supervisor import forward_report
        code="""import os,sys
from journal import Journal
from release_validation import paper_runtime,fixture_entry
j=Journal(sys.argv[1])
r,p=paper_runtime(j,100)
fixture_entry(r,100)
os._exit(17)
"""
        result=subprocess.run([sys.executable,"-c",code,str(self.db)],cwd=Path(__file__).resolve().parent,
                              capture_output=True,timeout=20)
        self.assertEqual(result.returncode,17,result.stderr.decode())
        with Journal(self.db) as j:
            r,p=paper_runtime(j,105)
            self.assertIsNotNone(r.supervisor.halt_reason)
            self.assertIsNotNone(p.position)
            book(r,106,110,111)
            self.assertIsNotNone(p.position)
            self.assertFalse(p.closed)
            r.supervisor.finish(107)
        report=forward_report(self.db,SYMBOL,now=110)
        self.assertEqual(report["supervisor"]["status"],"halted")
        self.assertIsNotNone(report["open_position"])
        self.assertEqual(report["qualification_metrics"]["closed_trades"],0)
        ops=run(self.db,SYMBOL,start=100,end=109,role="paper",now=110)
        self.assertEqual(ops["counts"]["recovered_exposure_starts"],1)
        self.assertTrue(ops["durable_halt_observed"])

    def test_invalid_window_and_missing_db(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.report()
        self.assertFalse(self.db.exists())
        with Journal(self.db):
            pass
        with self.assertRaises(ValueError):
            self.report(end=201)

if __name__=="__main__":
    unittest.main()
