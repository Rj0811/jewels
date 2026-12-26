import csv
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

from historical_import import Candle,load_csv,iso,utc_timestamp
from historical_timeframes import Frames,aggregate,compare_higher
from historical_strategy import scan
from historical_execution import simulate,POLICIES
from historical_backtest import run,parser,collect,partitions
from historical_optimization import evaluate,select
from historical_reporting import summarize

BASE=1800000000

def bar(i,o=100,h=100.5,l=99.5,c=100,v=1):
    return Candle(BASE+i*60,o,h,l,c,v)

def candidate(i=0,side="BUY"):
    return dict(trigger_ts=BASE+(i+1)*60,model="structure_continuation",side=side,
        reference_close=100,structural_stop=99 if side=="BUY" else 101,
        structural_target=104 if side=="BUY" else 96,zone="FVG",
        biases={k:"bullish" if side=="BUY" else "bearish" for k in ("5m","15m","1h")},
        regime="balanced",volatility="normal")

def execute(rows,name="structure_2r",**kw):
    values=dict(end=BASE+60*100,tick=.01,cost=.1,fixed_stop=1,horizon=2)
    values.update(kw)
    return simulate(rows,0,candidate(),POLICIES[name],**values)

class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
    def write(self,rows):
        p=self.root/"source.csv"
        with p.open("w",newline="") as f:
            w=csv.writer(f);w.writerow(["timestamp","open","high","low","close","volume"])
            w.writerows(rows)
        return p
    def test_user_sample_and_stamp(self):
        p=self.write([["2026-05-17T22:01:00.000Z",4528.97,4530.5199999999995,4525.51,4527.96,217],
                      ["2026-05-17T22:02:00.000Z",4528.03,4539.29,4528.03,4539.29,203]])
        a,q=load_csv(p,60,"open");b,_=load_csv(p,60,"close")
        self.assertEqual(a[0].ts-b[0].ts,60)
        self.assertEqual(a[0].volume,217);self.assertFalse(q["completeness_verified"])
    def test_gaps_duplicates_invalid_naive(self):
        p=self.write([[iso(BASE),100,101,99,100,1],[iso(BASE+120),100,101,99,100,0]])
        self.assertEqual(load_csv(p,60,"open")[1]["missing_intervals"],1)
        for rows in ([[iso(BASE),100,101,99,100,1]]*2,
                     [["2026-05-17T22:01:00",100,101,99,100,1]],
                     [[iso(BASE),100,99,98,100,1]],[[iso(BASE),100,101,99,100,-1]]):
            with self.assertRaises(ValueError):load_csv(self.write(rows),60,"open")
    def test_timezone_offset_normalized(self):
        self.assertEqual(utc_timestamp("2026-05-17T22:01:00Z"),utc_timestamp("2026-05-18T03:31:00+05:30"))

class FrameTests(unittest.TestCase):
    def test_only_closed_and_complete_buckets(self):
        f=Frames()
        for i in range(4):f.advance(bar(i))
        self.assertFalse(f.series[300])
        f.advance(bar(4));self.assertEqual(f.series[300][-1].volume,5)
        f.advance(bar(6));self.assertFalse(f.series[300])
        for i in range(7,10):f.advance(bar(i))
        self.assertFalse(f.series[300]) # incomplete 5m bucket
        for i in range(10,15):f.advance(bar(i))
        self.assertEqual(f.series[300][-1].ts,BASE+600)
        self.assertFalse(f.series[900])
    def test_supplied_higher_crosscheck_never_used(self):
        rows=[bar(i) for i in range(15)];higher=list(aggregate(rows,300))
        self.assertEqual(compare_higher(rows,higher,300)["ohlc_mismatches"],0)
        higher[0]=Candle(BASE,100,102,99,100,5)
        result=compare_higher(rows,higher,300)
        self.assertEqual(result["ohlc_mismatches"],1);self.assertFalse(result["used_for_signals"])

class ExecutionTests(unittest.TestCase):
    def test_ambiguous_stop_first(self):
        r=execute([bar(0),bar(1,h=103,l=98),bar(2)])
        self.assertEqual(r["reason"],"stop");self.assertEqual(r["ambiguous_candles"],1)
        self.assertAlmostEqual(r["net_points"],-1.1)
    def test_next_open_and_short_fill(self):
        rows=[bar(0),bar(1,o=100.5,h=101,l=97,c=98),bar(2)]
        r=simulate(rows,0,candidate(side="SELL"),POLICIES["structure_2r"],end=BASE+600,tick=.01,cost=.1,fixed_stop=1,horizon=2)
        self.assertEqual(r["entry"],100.5);self.assertEqual(r["reason"],"stop")
    def test_gap_censors_and_boundary_purges(self):
        r=execute([bar(0),bar(1),bar(3)])
        self.assertEqual(r["status"],"censored");self.assertIsNone(r["net_points"])
        self.assertEqual(execute([bar(0),bar(1),bar(2)],end=BASE+120)["reason"],"partition_boundary")
        self.assertEqual(execute([bar(0),bar(2)])["reason"],"missing_next_open")
    def test_contiguous_adverse_open_gap(self):
        r=execute([bar(0),bar(1),bar(2,o=97,h=98,l=96,c=97)])
        self.assertEqual(r["fills"][0]["price"],97)
        self.assertAlmostEqual(r["net_points"],-3.1)
    def test_partial_next_bar_trailing_and_cost_once(self):
        r=execute([bar(0),bar(1,h=101.5,l=99.5,c=101),bar(2,o=101,h=102.1,l=100.5,c=102)],"structure_partial_trail")
        self.assertEqual([x["fraction"] for x in r["fills"]],[.5,.5])
        self.assertAlmostEqual(r["net_points"],1.4)
        r=execute([bar(0),bar(1,h=101.5,l=99.5,c=101),bar(2,o=101,h=101.2,l=99.5,c=100)],"structure_partial_trail")
        self.assertAlmostEqual(r["net_points"],.4)
        self.assertFalse(r["ambiguous_candles"])
    def test_volume_proxy_requires_known_ratio(self):
        rows=[bar(0),bar(1,h=103,l=99.5),bar(2)]
        self.assertEqual(execute(rows,"volume_structure_2r")["reason"],"relative_volume_below_threshold")
        c=dict(candidate(),volume_ratio=1.5)
        r=simulate(rows,0,c,POLICIES["volume_structure_2r"],end=BASE+600,tick=.01,cost=.1,fixed_stop=1,horizon=2)
        self.assertEqual(r["status"],"complete")
    def test_stress_same_fill_path(self):
        rows=[bar(0),bar(1,h=105,l=99.5),bar(2)]
        a=execute(rows,"structure_pool",cost=.1)
        b=execute(rows,"structure_pool",cost=.5,selection_cost=.1)
        self.assertEqual(a["fills"],b["fills"]);self.assertAlmostEqual(a["net_points"]-b["net_points"],.4)

class StrategyTests(unittest.TestCase):
    def test_real_discovery_proxy_and_causality(self):
        f=Frames();rng=random.Random(3);price=100
        bars=[]
        for i in range(232):
            move=rng.choice([-2,-1,-.5,-.2,.2,.5,1,2])
            if i%53 in range(35,43):move*=3
            close=round(max(20,price+move),1)
            b=bar(i,price,round(max(price,close)+rng.choice([.1,.2,.5]),1),round(min(price,close)-rng.choice([.1,.2,.5]),1),close)
            f.advance(b);bars.append(b);price=close
        candidates,reason=scan(f,.1)
        self.assertEqual(reason,"candidate")
        c=next(c for c in candidates if c["model"]=="consolidation_raid_reversal")
        self.assertEqual(c["side"],"SELL");self.assertIsNone(c["orderflow"]);self.assertFalse(c["executable"])
        self.assertEqual(c["trigger_ts"],BASE+232*60)
        a,_=collect(bars,BASE,BASE+232*60,tick=.1)
        b,_=collect(bars+[bar(232,100,120,80,110)],BASE,BASE+232*60,tick=.1)
        self.assertEqual(a,b)

class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.csv=self.root/"x.csv"
        with self.csv.open("w",newline="") as f:
            w=csv.writer(f);w.writerow(["timestamp","open","high","low","close","volume"])
            for i in range(48):w.writerow([iso(BASE+i*60),100,105,99.5,100,1])
    def args(self,phase):
        return parser().parse_args(["--csv",str(self.csv),"--timestamp-convention","open","--provider","test","--volume-kind","unknown",
            "--tick",".01","--cost-points",".1","--stress-cost-points",".2","--fixed-stop-points","1","--min-complete","1",
            "--horizon-minutes","2","--phase",phase,"--out-dir",str(self.root/"output")])
    def test_frozen_phases_and_no_overwrite(self):
        scans=[]
        def fixture(rows,start,end,notify,tick):
            scans.append((start,end))
            sig=[(i,candidate(i)) for i,b in enumerate(rows) if start<=b.ts<end and (i%4)==0]
            return sig,{"signals":len(sig)}
        with patch("historical_backtest.collect",side_effect=fixture):
            d=run(self.args("development"),lambda _:None)
            self.assertTrue(d["selection"]["eligible"])
            self.assertEqual(len(scans),1);self.assertEqual(set(d["policies"]),set(POLICIES))
            with self.assertRaises(ValueError):run(self.args("holdout"),lambda _:None)
            v=run(self.args("validation"),lambda _:None)
            self.assertTrue(v["validation"]["passes"])
            h=run(self.args("holdout"),lambda _:None)
            self.assertEqual(h["selection"],d["selection"]);self.assertEqual(len(scans),3)
            self.assertEqual(scans[0][1],scans[1][0]);self.assertEqual(scans[1][1],scans[2][0])
            self.assertFalse(h["execution_enabled"])
            with self.assertRaises(ValueError):run(self.args("development"),lambda _:None)
    def test_holdout_sealed_on_no_evidence(self):
        d=run(self.args("development"),lambda _:None)
        self.assertFalse(d["selection"]["eligible"])
        v=run(self.args("validation"),lambda _:None)
        self.assertFalse(v["validation"]["passes"])
        with self.assertRaisesRegex(ValueError,"sealed"):run(self.args("holdout"),lambda _:None)
        self.assertFalse((self.root/"output"/"holdout.json").exists())
    def test_source_change_invalidates_frozen_contract(self):
        run(self.args("development"),lambda _:None)
        with self.csv.open("a") as f:f.write(f"{iso(BASE+48*60)},100,101,99,100,1\n")
        with self.assertRaisesRegex(ValueError,"frozen contract"):run(self.args("validation"),lambda _:None)

if __name__=="__main__":unittest.main()
