import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from journal import Journal
from probe_feed import probe

class Socket:
    def __init__(self, invalid=False, idle=False):
        self.invalid=invalid
        self.idle=idle
        self.messages=[]
    async def __aenter__(self):
        return self
    async def __aexit__(self,*args):
        return False
    async def send(self,raw):
        now=time.time()
        ts=round((now-.1)*1e6)
        self.messages=[
            dict(type="ob_l2",sy="X",ts=ts,b=[["99","10"]],a=[["100","10"]]),
            dict(type="trades",sy="X",t=ts,ts=ts,p="100.5" if self.invalid else "100",s=2,r="t")]
    async def recv(self):
        if self.messages:
            return json.dumps(self.messages.pop(0))
        await asyncio.sleep(10)

class RecorderTests(unittest.IsolatedAsyncioTestCase):
    async def record(self,path,invalid=False,seconds=.1,trade_window=2.5):
        with patch("probe_feed.discover",return_value={"tick_size":"1"}), patch("websockets.connect",return_value=Socket(invalid)):
            return await probe("X",seconds,str(path),trade_window=trade_window)

    async def test_persistent_reopen_and_drain(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"feed.sqlite"
            report=await self.record(path)
            self.assertTrue(report["basic_feed_check"])
            self.assertEqual(report["connections"],1)
            self.assertGreater(report["connected_seconds"],0)
            self.assertEqual(report["discarded_buffered_trades"],0)
            self.assertEqual(report["pending_at_end"],1)
            self.assertEqual(report["pending_after_drain"],0)
            with Journal(str(path)) as j:
                self.assertEqual([e["kind"] for e in j.replay("X")],["feed_reset","book","trade"])

    async def test_session_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"feed.sqlite"
            for _ in range(2):
                report=await self.record(path)
                self.assertTrue(report["basic_feed_check"])
                self.assertEqual(report["accepted"]["trade"],1)
                self.assertEqual(report["accepted"]["book"],1)
            with Journal(str(path)) as j:
                self.assertEqual(sum(e["kind"]=="trade" for e in j.replay("X")),2)

    async def test_idle_flush(self):
        report=await self.record(":memory:",seconds=1.5,trade_window=1.0)
        self.assertTrue(report["basic_feed_check"])
        self.assertEqual(report["pending_at_end"],0)
        self.assertEqual(report["accepted"]["trade"],1)

    async def test_invalid_buffered_trade_fails_reconciliation(self):
        report=await self.record(":memory:",invalid=True)
        self.assertFalse(report["basic_feed_check"])
        self.assertTrue(report["errors"])
        self.assertEqual(report["accepted"].get("trade",0),0)
        self.assertEqual(report["received"]["trades"],1)

    async def test_disconnect_counts_buffered_loss(self):
        class DroppingSocket(Socket):
            async def recv(self):
                if self.messages:
                    return await super().recv()
                raise OSError("connection lost")
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"feed.sqlite"
            with patch("probe_feed.discover",return_value={"tick_size":"1"}), patch("websockets.connect",side_effect=[DroppingSocket(),Socket()]):
                report=await probe("X",1.2,str(path),trade_window=.5)
            with Journal(path) as j:
                resets=[e["payload"] for e in j.replay("X") if e["kind"]=="feed_reset"]
            self.assertEqual([p["discarded_buffered_trades"] for p in resets],[0,1])
        self.assertEqual(report["connections"],2)
        self.assertEqual(report["interruptions"],1)
        self.assertEqual(report["discarded_buffered_trades"],1)
        self.assertGreater(report["connected_seconds"],0)
        self.assertEqual(report["received"]["trades"],2)
        self.assertEqual(report["accepted"]["trade"],1)
        self.assertFalse(report["basic_feed_check"])
