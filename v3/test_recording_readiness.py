import json
from http.server import ThreadingHTTPServer
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import urlopen

from api import handler
from journal import Journal
from recording_readiness import inspect, read_report


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.db=self.root/"market.sqlite"
        self.report=self.root/"readiness.json"
        self.settings=dict(start=100,end=220,train_seconds=40,test_seconds=40,horizon=6,
                           max_book_gap=2,max_trade_gap=5,now=221)

    def write(self,*,end=220,reset=None,book_gap=(),trade_gap=(),invalid=False,bad_bar=False):
        with Journal(self.db) as j:
            for t in range(100,end+1):
                if t==100 or t==reset:
                    j.append("X","feed_reset",t,{"reason":"session_start" if t==100 else "feed_interrupted"},observed_ts=t)
                if t not in trade_gap:
                    j.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)
                if t not in book_gap:
                    j.append("X","book",t,dict(buy=[dict(price=99,size=1)],sell=[dict(price=98 if invalid and t==110 else 100,size=1)]),observed_ts=t)
                if bad_bar and t==160:
                    j.append("X","bar",120,dict(interval=60,open=100,high=101,low=99,close=100),observed_ts=t)

    def check(self,**kw):
        return inspect(self.db,"X",**dict(self.settings,**kw))

    def test_full_coverage_does_not_authorize_execution(self):
        self.write()
        before=self.db.read_bytes()
        r=self.check()
        self.assertEqual(r["status"],"coverage_ready")
        self.assertEqual(r["coverage"]["folds_covered"],2)
        self.assertEqual(r["coverage"]["coverage_fraction"],1)
        self.assertTrue(r["latest_segment"]["book_recent"])
        self.assertFalse(r["latest_segment"]["bars"]["60"]["regime_ready"])
        self.assertFalse(r["paper_trading_ready"])
        self.assertFalse(r["execution_enabled"])
        self.assertIsNone(r["live_probability"])
        self.assertEqual(before,self.db.read_bytes())

    def test_partial_recording_and_stale_are_separate(self):
        self.write(end=180)
        r=self.check(now=1000)
        self.assertEqual(r["status"],"waiting")
        self.assertEqual(r["coverage"]["folds_covered"],1)
        self.assertAlmostEqual(r["coverage"]["coverage_fraction"],2/3)
        self.assertFalse(r["latest_segment"]["book_recent"])

    def test_book_gap_under_strict_audit_threshold_blocks_fold(self):
        self.write(book_gap=range(145,150))
        r=self.check()
        self.assertTrue(r["audit"]["basic_quality_check"])
        self.assertEqual(r["coverage"]["folds_covered"],0)
        self.assertEqual(r["continuity"]["book_breaks"],1)
        self.assertFalse(r["coverage"]["paper_interval_covered"])

    def test_trade_silence_is_not_mislabeled_feed_loss(self):
        self.write(trade_gap=range(145,155))
        r=self.check()
        self.assertTrue(r["audit"]["basic_quality_check"])
        self.assertEqual(r["continuity"]["trade_breaks"],1)
        self.assertFalse(r["coverage"]["paper_interval_covered"])

    def test_reset_never_joined(self):
        self.write(reset=180)
        r=self.check()
        self.assertEqual(r["coverage"]["segment_count"],2)
        self.assertFalse(r["audit"]["basic_quality_check"])
        self.assertEqual(r["coverage"]["folds_covered"],0)
        self.assertEqual(r["status"],"blocked")

    def test_invalid_global_audit_and_unclosed_bar_block(self):
        self.write(invalid=True,bad_bar=True)
        r=self.check()
        self.assertEqual(r["coverage"]["observed_joint_seconds"],0)
        self.assertEqual(r["continuity"]["invalid_bars"],1)
        self.assertEqual(r["status"],"blocked")

    def test_latest_candles_reset_and_contiguous_tail(self):
        with Journal(self.db) as j:
            for t in (60,120,240):
                j.append("X","bar",t,dict(interval=60,open=100,high=101,low=99,close=100),observed_ts=t+60)
            j.append("X","trade",300,dict(price=100,size=1,side="buy"),observed_ts=300)
            r=self.check(now=300)
            self.assertEqual(r["latest_segment"]["bars"]["60"]["contiguous_tail"],1)
            self.assertTrue(r["latest_segment"]["bars"]["60"]["fresh_at_recorded_time"])
            j.append("X","feed_reset",301,{"reason":"feed_interrupted"},observed_ts=301)
            r=self.check(now=301)
            self.assertEqual(r["latest_segment"]["bars"]["60"]["retained"],0)
            self.assertFalse(r["latest_segment"]["trade_recent"])

    def test_report_staleness_and_wrong_symbol(self):
        self.write()
        r=self.check()
        self.report.write_text(json.dumps(r))
        self.assertFalse(read_report(self.report,"X",now=222)["report_stale"])
        self.assertTrue(read_report(self.report,"X",now=500)["report_stale"])
        self.assertEqual(read_report(self.report,"Y",now=222)["status"],"unavailable")
        r["coverage"]["paper_interval_covered"]=False
        self.report.write_text(json.dumps(r))
        self.assertEqual(read_report(self.report,"X",now=222)["status"],"unavailable")
        r["coverage"]["paper_interval_covered"]=True
        r["paper_trading_ready"]=True
        self.report.write_text(json.dumps(r))
        self.assertEqual(read_report(self.report,"X",now=222)["status"],"unavailable")

    def test_api_explicit_file_and_no_path_override(self):
        import time
        self.write()
        self.report.write_text(json.dumps(self.check(now=time.time())))
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.db,"X",readiness_path=self.report))
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            with urlopen("http://127.0.0.1:"+str(server.server_port)+"/readiness?path=ignored",timeout=3) as r:
                self.assertEqual(json.load(r)["status"],"coverage_ready")
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_cli_refuses_journal_as_output(self):
        self.write()
        before=self.db.read_bytes()
        cmd=[sys.executable,str(Path(__file__).with_name("recording_readiness.py")),
             "--db",str(self.db),"--symbol","X","--out",str(self.db),
             "--start","100","--end","220","--train-seconds","40","--test-seconds","40",
             "--horizon","6","--max-book-gap","2","--max-trade-gap","5"]
        r=subprocess.run(cmd,capture_output=True,text=True,timeout=10)
        self.assertEqual(r.returncode,2,r.stderr)
        self.assertEqual(before,self.db.read_bytes())
        cmd[cmd.index("--out")+1]=str(self.report)
        r=subprocess.run(cmd,capture_output=True,text=True,timeout=10)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(json.loads(self.report.read_text())["status"],"coverage_ready")

    def test_missing_database_read_only(self):
        with self.assertRaises(sqlite3.Error):
            self.check()
        self.assertFalse(self.db.exists())

    def test_scan_pins_snapshot_while_recorder_appends(self):
        from audit import audit_connection
        self.write(end=180)
        with Journal(self.db) as writer:
            def audit_then_append(db,symbol):
                result=audit_connection(db,symbol)
                for t in range(181,221):
                    writer.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)
                    writer.append("X","book",t,dict(buy=[dict(price=99,size=1)],sell=[dict(price=100,size=1)]),observed_ts=t)
                return result
            with patch("recording_readiness.audit_connection",side_effect=audit_then_append):
                first=self.check()
            self.assertEqual(first["coverage"]["folds_covered"],1)
            self.assertEqual(first["audit"]["last_observed"],180)
            self.assertEqual(self.check()["coverage"]["folds_covered"],2)
