import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dashboard_data import market_snapshot
from forward_supervisor import forward_report
from journal import Journal,writer_lease
from runtime import Runtime
from test_paper import ledger,candidate


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"paper.sqlite"

    def runtime(self,j,now=100,**kw):
        p=ledger(j)
        r=Runtime(j,"X",1,paper=p,stop=4,supervised=True,**kw)
        r.supervisor.start(now)
        return r,p

    def book(self,r,ts,bid=99,ask=100,qty=20,now=None):
        r.handle(dict(symbol="X",type="l2_orderbook",timestamp=ts,
                      buy=[dict(price=bid,size=qty)],sell=[dict(price=ask,size=qty)]),
                 ts if now is None else now)

    def entry(self,r):
        self.book(r,100)
        r.pending_entry=(candidate(),100.25)
        self.book(r,100.3)

    def test_normal_depth_fill_exit_and_report(self):
        with Journal(self.path) as j:
            r,p=self.runtime(j)
            self.entry(r)
            self.assertIsNotNone(p.position)
            self.book(r,101,112,113)
            self.book(r,101.5,112,113)
            self.assertIsNone(p.position)
            self.assertEqual(len(p.closed),1)
            r.supervisor.heartbeat(102)
            r.supervisor.finish(103)
        before=self.path.read_bytes()
        report=forward_report(self.path,"X",now=104)
        self.assertEqual(report["supervisor"]["status"],"stopped")
        self.assertEqual(report["daily_observations"][0]["book_observations"],4)
        self.assertEqual(report["daily_observations"][0]["closed_trades"],1)
        self.assertFalse(report["execution_enabled"])
        self.assertEqual(before,self.path.read_bytes())

    def test_gap_with_open_position_is_durable_and_never_fabricates_exit(self):
        with Journal(self.path) as j:
            r,p=self.runtime(j)
            self.entry(r)
            with self.assertRaises(ValueError):
                self.book(r,106,112,113)
            self.assertIsNotNone(r.supervisor.halt_reason)
            self.assertIsNotNone(p.position)
            with patch("runtime.time.time",return_value=106):
                r.reset("feed_interrupted")
            self.book(r,107,112,113)
            self.assertIsNotNone(p.position)
            r.supervisor.finish(108)
        with Journal(self.path) as j:
            r,p=self.runtime(j,109)
            self.assertFalse(r.supervisor.active)
            self.book(r,110,112,113)
            self.assertIsNotNone(p.position)
            self.assertFalse(p.closed)
            self.assertEqual(sum(e["kind"]=="paper_supervisor_halt" for e in j.replay("X")),1)
        report=forward_report(self.path,"X",now=111)
        self.assertEqual(report["supervisor"]["status"],"halted")
        self.assertIsNotNone(report["open_position"])
        dashboard=market_snapshot(self.path,"X",now=111)
        self.assertEqual(dashboard["paper"]["supervisor"]["status"],"halted")

    def test_flat_gap_cancels_pending_without_permanent_halt(self):
        with Journal(self.path) as j:
            r,p=self.runtime(j)
            self.book(r,100)
            r.pending_entry=(candidate(),100.25)
            with self.assertRaises(ValueError):
                self.book(r,106)
            self.assertIsNone(r.pending_entry)
            self.assertIsNone(p.position)
            self.assertTrue(r.supervisor.active)
            with patch("runtime.time.time",return_value=106):
                r.reset("feed_interrupted")
            self.book(r,107)
            self.assertIsNone(p.position)

    def test_recovered_exposure_halts_after_crash_without_end(self):
        with Journal(self.path) as j:
            r,p=self.runtime(j)
            self.entry(r)
        with Journal(self.path) as j:
            r,p=self.runtime(j,105)
            self.assertFalse(r.supervisor.active)
            self.assertIn("recovered",r.supervisor.halt_reason)
            self.assertIsNotNone(p.position)
            self.book(r,106,112,113)
            self.assertFalse(p.closed)
            self.assertTrue(list(e for e in j.replay("X") if e["kind"]=="paper_session_start")[-1]["payload"]["prior_session_unclosed"])

    def test_partial_exit_state_remains_unresolved_at_reset(self):
        with Journal(self.path) as j:
            r,p=self.runtime(j)
            self.entry(r)
            self.book(r,101,112,113)
            self.book(r,101.3,112,113,qty=2)
            self.assertEqual(p.position["remaining"],"7.0")
            with patch("runtime.time.time",return_value=102):
                r.reset("feed_interrupted")
            self.book(r,103,112,113)
            self.assertEqual(p.position["remaining"],"7.0")
            self.assertEqual(len(p.position["exit_legs"]),1)
            self.assertFalse(p.closed)

    def test_denied_setup_not_retried_after_restart(self):
        with Journal(self.path) as j:
            r,p=self.runtime(j)
            self.book(r,100)
            r.pending_entry=(candidate(),100.25)
            self.book(r,100.3,qty=1)
            self.assertIsNone(p.position)
            ident=next(iter(r.supervisor.attempted))
            self.assertFalse(r.supervisor.can_queue(ident,100.3))
            r.supervisor.finish(101)
        with Journal(self.path) as j:
            r,p=self.runtime(j,102)
            self.book(r,103)
            self.assertTrue(r.supervisor.active)
            self.assertFalse(r.supervisor.can_queue(ident,103))

    def test_configuration_change_halts_flat_restart(self):
        with Journal(self.path) as j:
            r,p=self.runtime(j)
            r.supervisor.finish(101)
        with Journal(self.path) as j:
            r,p=self.runtime(j,102,paper_max_book_gap=4)
            self.assertFalse(r.supervisor.active)
            self.assertIn("configuration changed",r.supervisor.halt_reason)

    def test_heartbeat_stale_and_zero_exit_day(self):
        with Journal(self.path) as j:
            r,p=self.runtime(j)
            self.book(r,100)
            r.supervisor.heartbeat(101)
        report=forward_report(self.path,"X",now=130)
        self.assertEqual(report["supervisor"]["status"],"heartbeat_stale")
        self.assertEqual(report["daily_observations"][0]["book_observations"],1)
        self.assertEqual(report["daily_observations"][0]["closed_trades"],0)

    def test_writer_lease_conflict_and_reacquisition(self):
        with writer_lease(self.path):
            with self.assertRaises(ValueError):
                with writer_lease(self.path):
                    self.fail("concurrent writer acquired lease")
        with writer_lease(self.path):
            pass

    def test_run_wrapper_closes_session_on_cancel(self):
        with Journal(self.path) as j:
            r=Runtime(j,"X",1,paper=ledger(j),stop=4,supervised=True)
            async def cancel(**kwargs):
                raise asyncio.CancelledError
            with patch.object(r,"_run_feed",side_effect=cancel):
                with self.assertRaises(asyncio.CancelledError):
                    asyncio.run(r.run())
            self.assertEqual([e["kind"] for e in j.replay("X")],
                             ["paper_session_start","paper_session_end"])

    def test_silent_socket_timer_halts_open_position(self):
        with Journal(self.path) as j:
            r,p=self.runtime(j)
            self.entry(r)
            with self.assertRaises(ValueError):
                r.check_paper_time(106)
            self.assertFalse(r.supervisor.active)
            self.assertIsNotNone(p.position)

    def test_legacy_open_ledger_is_not_adopted(self):
        from test_paper import quote
        with Journal(self.path) as j:
            p=ledger(j)
            p.consider(candidate(),quote(),100)
            r,p=self.runtime(j,101)
            self.assertFalse(r.supervisor.active)
            self.assertIsNotNone(p.position)
            self.assertIn("recovered",r.supervisor.halt_reason)
