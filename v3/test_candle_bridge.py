import unittest
from unittest.mock import patch
from journal import Journal
from runtime import Runtime
from pipeline import Pipeline
from test_history_integration import history

BASE=1800000000

def trade(r,offset,price=100):
    t=BASE+offset
    r.handle(dict(symbol="X",type="all_trades",timestamp=t,buyer_role="taker",
                  trade_id=offset,price=price,size=2),t)

def row(t,price=100):
    return dict(ts=t,open=price,high=price+1,low=price-1,close=price)

def timestamps(r,i):
    return [b.ts for b in r.pipeline.bars[i]]

class CandleBridgeTests(unittest.TestCase):
    def test_crossed_request_boundary_does_not_reject_bootstrap(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.seed_history(history(BASE),BASE+65,requested_at=BASE)
            self.assertEqual(timestamps(r,60)[-1],BASE-60)
            self.assertTrue(all(e["observed_ts"]==BASE+65 for e in j.replay("X")))
            self.assertIsNone(r.pipeline.started)

    def test_defer_then_repair_without_synthetic_trades(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.seed_history(history(BASE),BASE)
            trade(r,10)
            trade(r,61,102)
            trade(r,119,104)
            trade(r,121,103)
            self.assertEqual(r.history_gaps()[60],(BASE,BASE+60))
            self.assertEqual(timestamps(r,60)[-1],BASE-60)
            self.assertIn(BASE+60,r.deferred_bars[60])
            r.reconcile_history(60,BASE,BASE+60,[row(BASE)],BASE+122)
            self.assertEqual(timestamps(r,60)[-3:],[BASE-60,BASE,BASE+60])
            self.assertEqual(r.pipeline.bars[60][-1].open,102)
            self.assertEqual(r.pipeline.bars[60][-1].close,104)
            self.assertFalse(r.deferred_bars[60])
            self.assertEqual(len(r.pipeline.engine.trades),4)
            events=list(j.replay("X"))
            self.assertEqual([e["payload"]["source"] for e in events if e["kind"]=="bar"][-2:],
                             ["historical_rest_repair","live_trade"])
            self.assertEqual([e["observed_ts"] for e in events if e["kind"]=="bar"][-2:],[BASE+122]*2)
            p=Pipeline("X",1)
            for e in events:
                p.ingest(e)
            self.assertEqual(list(p.bars[60]),list(r.pipeline.bars[60]))
            self.assertEqual(len(p.engine.trades),4)

    def test_repair_both_intervals(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.seed_history(history(BASE),BASE)
            for offset in (10,61,121,181,241,301):
                trade(r,offset)
            self.assertEqual(r.history_gaps()[300],(BASE,BASE+300))
            r.reconcile_history(300,BASE,BASE+300,[row(BASE)],BASE+302)
            self.assertEqual(timestamps(r,300)[-2:],[BASE-300,BASE])
            self.assertNotIn(300,r.history_gaps())
            self.assertIn(60,r.history_gaps())

    def test_missing_rows_and_future_repair_leave_state_unchanged(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.seed_history(history(BASE),BASE)
            trade(r,10)
            trade(r,121)
            before=list(j.replay("X"))
            for rows,now in (([row(BASE)],BASE+122),([row(BASE),row(BASE+60)],BASE+119)):
                with self.assertRaises(ValueError):
                    r.reconcile_history(60,BASE,BASE+120,rows,now)
                self.assertEqual(list(j.replay("X")),before)
            r.reconcile_history(60,BASE,BASE+120,[row(BASE),row(BASE+60)],BASE+122)
            with self.assertRaises(ValueError):
                r.reconcile_history(60,BASE,BASE+120,[row(BASE),row(BASE+60)],BASE+123)

    def test_reset_discards_deferred_and_requires_new_bootstrap(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.seed_history(history(BASE),BASE)
            for offset in (10,61,121):
                trade(r,offset)
            self.assertTrue(r.deferred_bars[60])
            with patch("runtime.time.time",return_value=BASE+122):
                r.reset("feed_interrupted")
            self.assertFalse(r.history_seeded)
            self.assertFalse(r.history_gaps())
            self.assertFalse(r.deferred_bars[60])
            self.assertEqual(len(r.pipeline.engine.trades),0)
            r.seed_history(history(BASE+122),BASE+122)
            self.assertIsNone(r.pipeline.started)
            self.assertIsNone(r.pipeline.snapshot()["candidate"])

    def test_gap_readiness_visible_before_trade_warmup(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.seed_history(history(BASE),BASE)
            trade(r,121)
            out=r.pipeline.snapshot()
            self.assertTrue(out["readiness"]["bars_60_contiguous"])
            self.assertFalse(out["readiness"]["bars_60_fresh"])
            self.assertFalse(out["readiness"]["profile_warmup"])
            self.assertIsNone(out["candidate"])


class AutomaticRepairTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_loop_repairs_gap_and_journals_acquisition(self):
        import asyncio
        import contextlib
        import io
        import json
        from unittest.mock import Mock

        state={"now":BASE}
        repaired=asyncio.Event()

        class Socket:
            def __init__(self):
                self.offsets=iter((10,61,121))
            async def __aenter__(self):
                return self
            async def __aexit__(self,*args):
                return False
            async def send(self,raw):
                pass
            async def recv(self):
                await asyncio.sleep(.01)
                offset=next(self.offsets,None)
                if offset is None:
                    await asyncio.sleep(.03)
                    state["now"]+=1
                    if repaired.is_set():
                        # Allow the main loop one more turn to consume the result.
                        if state["now"]>=BASE+125:
                            raise asyncio.CancelledError
                    return json.dumps({"type":"heartbeat"})
                state["now"]=BASE+offset
                return json.dumps(dict(symbol="X",type="all_trades",timestamp=state["now"],
                                       buyer_role="taker",trade_id=offset,price=100,size=1))

        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.clock.observe=Mock()
            original=r.reconcile_history
            def record(*args):
                original(*args)
                repaired.set()
            r.reconcile_history=record
            with patch("runtime.time.time",side_effect=lambda:state["now"]), \
                 patch("history.bootstrap",side_effect=lambda symbol,now:history(now)), \
                 patch("history.load_range",side_effect=lambda symbol,interval,start,end:[row(t) for t in range(start,end,interval)]), \
                 patch("websockets.connect",return_value=Socket()), \
                 contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(r.run(historical_bootstrap=True),2)
            bars=[e for e in j.replay("X") if e["kind"]=="bar" and e["payload"].get("source")=="historical_rest_repair"]
            self.assertEqual([e["exchange_ts"] for e in bars],[BASE])
            self.assertGreaterEqual(bars[0]["observed_ts"],BASE+60)
            self.assertTrue(repaired.is_set())

    async def test_reconnect_bootstraps_new_segment_only_once(self):
        import asyncio
        import contextlib
        import io
        import json
        from unittest.mock import Mock

        state={"now":BASE}
        class Socket:
            def __init__(self,disconnect):
                self.disconnect=disconnect
                self.sent=False
            async def __aenter__(self):
                return self
            async def __aexit__(self,*args):
                return False
            async def send(self,raw):
                pass
            async def recv(self):
                if self.disconnect and not self.sent:
                    self.sent=True
                    state["now"]=BASE+10
                    return json.dumps(dict(symbol="X",type="all_trades",timestamp=state["now"],
                                           buyer_role="taker",trade_id="first",price=100,size=1))
                state["now"]+=1
                if self.disconnect:
                    raise OSError("test disconnect")
                raise asyncio.CancelledError

        with Journal(":memory:") as j:
            r=Runtime(j,"X",1)
            r.clock.observe=Mock()
            with patch("runtime.time.time",side_effect=lambda:state["now"]), \
                 patch("history.bootstrap",side_effect=lambda symbol,now:history(now)) as bootstrap, \
                 patch("websockets.connect",side_effect=[Socket(True),Socket(False)]), \
                 patch("runtime.logging.exception"),contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(r.run(historical_bootstrap=True),3)
            self.assertEqual(bootstrap.call_count,2)
            events=list(j.replay("X"))
            resets=[e for e in events if e["kind"]=="feed_reset"]
            self.assertEqual([e["payload"]["reason"] for e in resets],
                             ["session_start","feed_interrupted","feed_interrupted"])
            second=[e for e in events if resets[1]["seq"]<e["seq"]<resets[2]["seq"]]
            self.assertEqual(sum(e["kind"]=="bar" for e in second),200)
            self.assertFalse(any(e["kind"]=="trade" for e in second))
