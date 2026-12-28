import csv
from decimal import Decimal as D
import hashlib
from pathlib import Path
import tempfile
import unittest
import zipfile
from unittest.mock import patch
from binance_archive import location,checksum,records,download
from binance_replay import (Tape,load_tape,load_depth,reconcile,evidence,outcome,eligible,
    schedule,RAW,AGG,DEPTH,BANDS,start_ms,stress)

BASE=start_ms("2026-12-24")
CFG=dict(tick=.01,cost_points=.2,stress_cost_points=.4,window_seconds=120,bucket_ticks=5,
    stack_min_volume=5,horizon_minutes=1,latency_ms=250,max_entry_wait_ms=5000,max_trade_age_ms=60000,
    max_depth_age_ms=45000,delta_threshold=.1,depth_threshold=.1)
def tape(rows):
    t=Tape();t.kind="trades"
    for ts,p,q,b in rows:t.append(BASE+ts,D(str(p)),D(str(q)),b)
    return t
def candidate():
    return dict(trigger_ts=(BASE+120000)//1000,side="BUY",structural_stop=98,model="test")
def write(path,header,rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    import io
    f=io.StringIO();w=csv.writer(f);w.writerow(header);w.writerows(rows)
    with zipfile.ZipFile(path,"w") as z:z.writestr(path.with_suffix(".csv").name,f.getvalue())
    path.with_name(path.name+".CHECKSUM").write_text(hashlib.sha256(path.read_bytes()).hexdigest()+"  "+path.name+"\n")

class ArchiveTests(unittest.TestCase):
    def test_valid_and_corrupt_checksum(self):
        with tempfile.TemporaryDirectory() as d:
            p,url=location(d,"XAUUSDT","2026-12-24","trades")
            write(p,RAW,[[1,100,1,100,BASE+1,"false"]])
            self.assertEqual(len(list(records(p,RAW))),1)
            self.assertEqual(download(d,"XAUUSDT","2026-12-24","trades")["status"],"verified_cached")
            p.write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError,"SHA256 mismatch"):checksum(p)
    def test_kline_path_and_symbol_allowlist(self):
        p,url=location("root","XAUUSDT","2026-12-24","markPriceKlines")
        self.assertIn("/markPriceKlines/XAUUSDT/1m/",url)
        self.assertEqual(p.name,"XAUUSDT-1m-2026-12-24.zip")
        with self.assertRaises(ValueError):location("root","../bad","2026-12-24","trades")
    def test_trade_order_and_aggressor(self):
        with tempfile.TemporaryDirectory() as d:
            p,_=location(d,"XAUUSDT","2026-12-24","aggTrades")
            write(p,AGG,[[1,100,2,11,12,BASE+1,"true"],[2,101,3,13,13,BASE+2,"false"]])
            t=load_tape(p,"aggTrades",BASE)
            self.assertEqual(list(t.buys),[0,1])
            self.assertEqual(t.minute[BASE][5],D(3))
            write(p,AGG,[[1,100,2,11,12,BASE+1,"true"],[1,101,3,13,13,BASE+2,"false"]])
            with self.assertRaisesRegex(ValueError,"unordered"):load_tape(p,"aggTrades",BASE)
    def test_depth_complete_and_duplicate(self):
        with tempfile.TemporaryDirectory() as d:
            p,_=location(d,"XAUUSDT","2026-12-24","bookDepth")
            r=[["2026-12-24 00:00:01",str(b),str(abs(b)),str(abs(b)*100)] for b in sorted(BANDS)]
            write(p,DEPTH,r)
            self.assertEqual(load_depth(p,BASE)[BASE+1000]["0.2"]["imbalance"],0)
            write(p,DEPTH,r[:-1]);self.assertIsNone(load_depth(p,BASE)[BASE+1000])
            write(p,DEPTH,r+[r[-1]])
            with self.assertRaisesRegex(ValueError,"duplicate"):load_depth(p,BASE)

class ReplayTests(unittest.TestCase):
    def test_reconciliation_rejects_bad_minute(self):
        t=tape([(10,100,2,True),(20,101,1,False)])
        expected={BASE:[D(100),D(101),D(100),D(101),D(3),D(2),2]}
        self.assertEqual(reconcile(t,expected)[1]["matched"],1)
        expected[BASE][4]=D(4)
        self.assertEqual(reconcile(t,expected)[0][BASE],["volume"])
    def test_no_future_trade_or_depth(self):
        t=tape([(60000,100,2,True),(119999,100,1,False),(120000,900,900,True)])
        books={BASE+90000:{"0.2":{"imbalance":.5}},BASE+120000:{"0.2":{"imbalance":-.5}}}
        e=evidence(t,books,sorted(books),{},BASE+120000,BASE,CFG)
        self.assertEqual(e["flow"]["count"],2)
        self.assertEqual(e["flow"]["delta"],1)
        self.assertEqual(e["depth"]["0.2"]["imbalance"],.5)
    def test_bad_feature_minute_and_stale_depth(self):
        t=tape([(119999,100,2,True)])
        books={BASE+1000:{"0.2":{"imbalance":.5}}}
        e=evidence(t,books,sorted(books),{BASE:["volume"]},BASE+120000,BASE,CFG)
        self.assertIsNone(e["flow"]);self.assertIsNone(e["depth"])
        self.assertEqual(e["flow_unavailable_reason"],"unreconciled_feature_minute")
    def test_entry_latency_and_target(self):
        t=tape([(120000,500,1,True),(120250,100,1,True),(121000,104,1,True)])
        r=outcome(t,candidate(),{},BASE+86400000,CFG)
        self.assertEqual(r["entry"],100);self.assertEqual(r["reason"],"target")
        self.assertAlmostEqual(r["net_points"],3.8)
        self.assertAlmostEqual(stress(r,CFG)["net_points"],3.6)
    def test_censor_unreconciled_and_stale_path(self):
        t=tape([(120250,100,1,True),(121000,104,1,True)])
        r=outcome(t,candidate(),{BASE+120000:["volume"]},BASE+86400000,CFG)
        self.assertEqual(r["status"],"censored");self.assertIsNone(r["net_points"])
        cfg=dict(CFG,horizon_minutes=2,max_trade_age_ms=1000)
        t=tape([(120250,100,1,True),(122000,104,1,True)])
        self.assertEqual(outcome(t,candidate(),{},BASE+86400000,cfg)["reason"],"unreconciled_or_stale_path")
    def test_boundary_and_late_fill(self):
        t=tape([(130000,100,1,True)])
        self.assertEqual(outcome(t,candidate(),{},BASE+150000,CFG)["reason"],"day_boundary")
        self.assertEqual(outcome(t,candidate(),{},BASE+86400000,CFG)["reason"],"no_timely_entry_print")
    def test_stop_fill_at_observed_adverse_price(self):
        t=tape([(120250,100,1,True),(121000,97,1,False)])
        r=outcome(t,candidate(),{},BASE+86400000,CFG)
        self.assertEqual(r["reason"],"stop");self.assertAlmostEqual(r["net_points"],-3.2)
    def test_filters_dont_turn_missing_data_into_confirmation(self):
        e=dict(flow=None,depth=None,trigger_ms=BASE+120000)
        self.assertIsNone(eligible("control",candidate(),e,CFG))
        self.assertEqual(eligible("delta",candidate(),e,CFG),"flow_unavailable")
        self.assertEqual(eligible("depth",candidate(),e,CFG),"depth_unavailable")
    def test_schedule_overlap_and_rejected_counterfactual(self):
        t=tape([(120250,100,1,True),(121000,104,1,True)])
        c=candidate();r=outcome(t,c,{},BASE+86400000,CFG)
        row=dict(candidate=c,reference=r,evidence=dict(trigger_ms=BASE+120000,flow=None,depth=None))
        a=schedule([row,row],"control",CFG);b=schedule([row],"delta",CFG)
        self.assertEqual(a["metrics"]["complete"],1);self.assertEqual(a["skips"],{"overlap":1})
        self.assertEqual(b["rejected_independent"]["flow_unavailable"]["metrics"]["wins"],1)

if __name__=="__main__":unittest.main()
