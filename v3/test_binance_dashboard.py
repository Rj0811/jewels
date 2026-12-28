import json
import http.client
from http.server import HTTPServer
from threading import Thread
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from binance_dashboard import Inspector, read_report, replay_frames, handler
from binance_replay import VERSION, outcome, POLICIES, schedule
from test_binance_replay import BASE, CFG, tape, candidate


class ReplayInspectorTests(unittest.TestCase):
    def test_exit_print_not_later_same_timestamp(self):
        t = tape([(120250,100,1,True),(120500,101,1,True),(121000,104,1,True),
                  (121000,110,1,True),(121001,111,1,True)])
        c = candidate(); r = outcome(t,c,{},BASE+86400000,CFG)
        self.assertEqual(r["reason"],"target")
        frames, step, gap = replay_frames(t,c,r,{},BASE+86400000,CFG)
        self.assertEqual(step,1000)
        self.assertIsNone(gap)
        self.assertEqual(max(f["high"] for f in frames),104)
        self.assertEqual(frames[-1]["ts"],r["exit_ms"])
        self.assertEqual(sum(f["count"] for f in frames),3)

    def test_no_early_bucket_reveal_and_entry_boundary(self):
        t = tape([(120100,99,1,True),(120250,100,1,True),(120900,101,1,True),
                  (121000,104,1,True)])
        c = candidate(); r=outcome(t,c,{},BASE+86400000,CFG)
        frames,_,_=replay_frames(t,c,r,{},BASE+86400000,CFG)
        self.assertEqual([f["ts"]-BASE for f in frames],[120100,120900,121000])
        self.assertEqual(frames[1]["first_ms"],r["entry_ms"])

    def test_censored_path_hides_untrusted_prints(self):
        t=tape([(120250,100,1,True),(120900,101,1,True),(121500,103,1,True)])
        cfg=dict(CFG,max_trade_age_ms=500)
        c=candidate(); r=outcome(t,c,{},BASE+86400000,cfg)
        self.assertEqual(r["status"],"censored")
        frames,_,gap=replay_frames(t,c,r,{},BASE+86400000,cfg)
        self.assertEqual(gap,BASE+120250)
        self.assertEqual(len(frames),1)

    def test_entry_minute_bad_has_no_path(self):
        t=tape([(120250,100,1,True),(120900,101,1,True)])
        c=candidate(); bad={BASE+120000:["volume"]}
        r=outcome(t,c,bad,BASE+86400000,CFG)
        self.assertEqual(replay_frames(t,c,r,bad,BASE+86400000,CFG)[0],[])

    def test_timeout_excludes_horizon_print(self):
        t=tape([(120250,100,1,True),(179999,101,1,True),(180000,104,1,True)])
        c=candidate(); r=outcome(t,c,{},BASE+86400000,CFG)
        self.assertEqual(r["reason"],"timeout")
        frames,_,_=replay_frames(t,c,r,{},BASE+86400000,CFG)
        self.assertEqual(frames[-1]["close"],101)

    def test_report_rejects_revision_and_policy_tampering(self):
        d=dict(day="2026-12-24",symbol="XAUUSDT",tape_kind="trades",ledger=[],policies={p:schedule([],p,CFG) for p in POLICIES})
        r=dict(version=VERSION,revision="test",symbol="XAUUSDT",settings=CFG,days=[d],execution_enabled=False,live_trading_ready=False,live_probability=None)
        with tempfile.TemporaryDirectory() as directory,patch("binance_dashboard.revision",return_value="test"):
            p=Path(directory)/"report.json";p.write_text(json.dumps(r))
            self.assertEqual(read_report(p),r)
            d["policies"]["control"]["decisions"]=[{"index":0,"disposition":"admitted"}]
            p.write_text(json.dumps(r))
            with self.assertRaisesRegex(ValueError,"policy"):read_report(p)
            r["revision"]="wrong";p.write_text(json.dumps(r))
            with self.assertRaisesRegex(ValueError,"revision"):read_report(p)

    def test_http_read_only_assets_and_host_guard(self):
        inspector=Inspector(".",[])
        with HTTPServer(("127.0.0.1",0),handler(inspector)) as server:
            thread=Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                def request(method,path,headers=None):
                    conn=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=5)
                    try:
                        conn.request(method,path,headers=headers or {})
                        result=conn.getresponse()
                        return result.status,result.read()
                    finally:conn.close()
                self.assertEqual(request("GET","/api/reports"),(200,b"[]"))
                self.assertIn(b"Trade replay inspector",request("GET","/")[1])
                self.assertEqual(request("GET","/api/trade?report=-1&day=2026-12-24&index=0")[0],400)
                self.assertEqual(request("GET","/api/reports",{"Host":"external.example"})[0],403)
                self.assertEqual(request("POST","/api/trade")[0],501)
            finally:
                server.shutdown();thread.join()
    
    def test_paths_are_selected_by_id_not_user_path(self):
        i=Inspector(".",[])
        with self.assertRaisesRegex(ValueError,"unknown report"):i.lookup(-1,"../../etc")


if __name__=="__main__":unittest.main()
