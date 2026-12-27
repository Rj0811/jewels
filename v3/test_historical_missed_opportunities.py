import unittest
import csv
import tempfile
from pathlib import Path
from argparse import Namespace
from historical_backtest import run as original_run, parser as original_parser
from historical_import import iso
from historical_missed_opportunities import run
from unittest.mock import patch
from test_historical_backtest import BASE, bar, candidate
from historical_timeframes import Frames
from historical_optimization import evaluate
from historical_missed_opportunities import (audit_policy, alternatives, schedule, fresh_windows,
    choose, frozen_selection, CONTROL, CATALOG, PLAN, gates, collect_discovery)

CFG=dict(tick=.01,cost_points=.1,stress_cost_points=.2,fixed_stop_points=1,horizon_minutes=3,min_complete=30)
END=BASE+60*40

class MissedTests(unittest.TestCase):
    def test_all_overlap_replayed_beyond_original_example_cap(self):
        rows=[bar(i) for i in range(10)]
        signals=[(0,candidate())]+[(1,candidate(1)) for _ in range(115)]
        old=evaluate(rows,signals,"structure_pool",CFG,END)
        self.assertEqual(len(old["overlap_examples"]),100)
        result=audit_policy(rows,signals,"structure_pool",CFG,END,old)
        self.assertTrue(result["original_reconciled"])
        self.assertEqual(result["rejected"],115)
        self.assertEqual(len(result["ledger"]),115)
        self.assertEqual(result["by_reason"]["overlap"]["strict_policy"]["complete"],115)

    def test_target_rejection_not_strict_profit(self):
        rows=[bar(0),bar(1,h=103),bar(2),bar(3)]
        c=dict(candidate(),structural_target=101)
        r=audit_policy(rows,[(0,c)],"structure_pool",CFG,END)
        g=r["by_reason"]["structural_net_rr_below_2"]
        self.assertEqual(g["strict_policy"]["unscorable"],1)
        self.assertEqual(g["standardized_2r"]["positive"],1)
        self.assertEqual(g["standardized_2r"]["positive_after_stress"],1)

    def test_boundary_and_missing_next_open_unscorable(self):
        r=audit_policy([bar(0),bar(2)],[(0,candidate())],"structure_pool",CFG,BASE+60)
        self.assertEqual(r["by_reason"]["partition_boundary"]["standardized_2r"]["unscorable"],1)
        r=audit_policy([bar(0),bar(2)],[(0,candidate())],"structure_pool",CFG,END)
        self.assertEqual(r["by_reason"]["missing_next_open"]["standardized_2r"]["unscorable"],1)

    def test_censored_overlap_not_win(self):
        rows=[bar(0),bar(1),bar(3)]
        # Two simultaneous candidates; the first is admitted, the second overlaps.
        r=audit_policy(rows,[(0,candidate()),(0,candidate())],"structure_pool",CFG,END)
        g=r["by_reason"]["overlap"]["standardized_2r"]
        self.assertEqual(g["censored"],1)
        self.assertEqual(g["positive"],0)

    def test_mismatch_rejected(self):
        rows=[bar(i) for i in range(8)]
        with self.assertRaisesRegex(ValueError,"mismatch"):
            audit_policy(rows,[(0,candidate())],"structure_pool",CFG,END,dict(signals=2))

    def test_all_policy_reconciliation(self):
        from historical_execution import POLICIES
        rows=[bar(i) for i in range(12)]
        signals=[(i,candidate(i)) for i in range(8)]
        for name in POLICIES:
            with self.subTest(name=name):
                r=audit_policy(rows,signals,name,CFG,END,evaluate(rows,signals,name,CFG,END))
                self.assertEqual(r["admitted"]+r["rejected"],len(signals))

    def frames(self,latest):
        f=Frames()
        for i in range(20):f.advance(bar(i,o=100,h=101,l=99,c=100.2))
        f.advance(latest)
        return f

    def test_sweep_causal_and_same_side_suppressed(self):
        f=self.frames(bar(20,o=99,h=100.5,l=98,c=100))
        x,n=alternatives(f,[],"no_fresh_zone_retest",.01)
        self.assertEqual(x[0]["model"],"range_sweep_reclaim")
        self.assertEqual(x[0]["side"],"BUY")
        self.assertAlmostEqual(x[0]["structural_stop"],97.99)
        self.assertEqual(x[0]["trigger_ts"],BASE+21*60)
        self.assertFalse(x[0]["executable"]);self.assertIsNone(x[0]["orderflow"])
        self.assertEqual(alternatives(f,[candidate(20)],"candidate",.01),([],1))
        extra,_=alternatives(f,[candidate(20,"SELL")],"candidate",.01)
        self.assertTrue(extra[0]["setup"]["opposite_native"])

    def test_displacement_and_gap_reset(self):
        f=self.frames(bar(20,o=100,h=102,l=99.9,c=101.8))
        x,_=alternatives(f,[],"unknown_structure",.01)
        self.assertEqual([c["model"] for c in x],["displaced_range_break"])
        f.advance(bar(22,o=100,h=110,l=90,c=105))
        self.assertEqual(alternatives(f,[],"warming_up",.01),([],0))

    def test_trend_reclaim_requires_alignment(self):
        f=Frames()
        for i in range(18):f.advance(bar(i))
        for b in [bar(18,c=100.3),bar(19,c=100.1),bar(20,c=99.8),bar(21,o=100,h=101,l=99.8,c=100.8)]:f.advance(b)
        with patch.object(f,"result",return_value={"bias":"bullish"}):
            x,_=alternatives(f,[],"unknown_structure",.01,["trend_pullback_reclaim"])
        self.assertEqual(x[0]["model"],"trend_pullback_reclaim")
        with patch.object(f,"result",return_value={"bias":"bearish"}):
            self.assertEqual(alternatives(f,[],"unknown_structure",.01,["trend_pullback_reclaim"]),([],0))

    def test_native_priority_and_novel_count(self):
        rows=[bar(i) for i in range(8)]
        r=schedule(rows,[(0,candidate())],[(0,dict(candidate(),model="range_sweep_reclaim"))],CFG,END)
        self.assertEqual(r["metrics"]["total"],1)
        self.assertEqual(r["novel_skips"],{"overlap":1})
        self.assertEqual(r["novel_metrics"]["total"],0)
        self.assertEqual(r["novel_ledger"][0]["disposition"],"overlap")

    def test_fresh_overlap_and_minimum(self):
        original={"last_close":BASE}
        with self.assertRaisesRegex(ValueError,"overlaps"):
            fresh_windows({"first_open":BASE-60,"last_close":BASE+30*86400},original)
        with self.assertRaisesRegex(ValueError,"seven"):
            fresh_windows({"first_open":BASE,"last_close":BASE+13*86400},original)
        self.assertEqual(fresh_windows({"first_open":BASE,"last_close":BASE+14*86400},original),
            [[BASE,BASE+7*86400],[BASE+7*86400,BASE+14*86400]])

    def test_no_candidate_without_novel_sample(self):
        p=schedule([bar(i) for i in range(10)],[],[],CFG,END)
        f={"policies":{name:p for name in [CONTROL,*CATALOG]}}
        self.assertFalse(choose([f]*3,CFG)["eligible"])
        self.assertFalse(gates(p,p,CFG)["novel_sample"])
        with self.assertRaises(ValueError):choose([f]*2,CFG)

    def test_discovery_does_not_read_next_fold(self):
        rows=[bar(i) for i in range(25)]
        rows[20]=bar(20,o=100,h=102,l=99.9,c=101.8)
        a=collect_discovery(rows,BASE,BASE+21*60,CFG,list(CATALOG),lambda _:None)
        rows[-1]=bar(24,o=100,h=110,l=90,c=109)
        self.assertEqual(a,collect_discovery(rows,BASE,BASE+21*60,CFG,list(CATALOG),lambda _:None))

class WorkflowTests(unittest.TestCase):
    def test_real_original_reports_audit_and_sealed_exploration(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);csv_path=root/"source.csv";prior=root/"prior";out=root/"new"
            with csv_path.open("w",newline="") as f:
                w=csv.writer(f);w.writerow(["timestamp","open","high","low","close","volume"])
                for i in range(120):w.writerow([iso(BASE+i*60),100,100.5,99.5,100,1])
            for phase in ("development","validation"):
                original_run(original_parser().parse_args(["--csv",str(csv_path),"--timestamp-convention","open",
                    "--provider","test","--volume-kind","unknown","--tick",".01","--cost-points",".1",
                    "--stress-cost-points",".2","--fixed-stop-points","1","--horizon-minutes","1","--phase",phase,
                    "--out-dir",str(prior)]),lambda _:None)
            args=Namespace(prior_dir=str(prior),out_dir=str(out),csv=str(csv_path),fresh_csv=None,phase="audit",confirm_unseen=False)
            audit=run(args,lambda _:None)
            self.assertEqual(set(audit["partitions"]),{"development","validation"})
            self.assertTrue(all(p["original_reconciled"] for f in audit["partitions"].values() for p in f["policies"].values()))
            with self.assertRaisesRegex(ValueError,"already exists"):run(args,lambda _:None)
            args.phase="explore"
            from historical_missed_opportunities import collect_discovery as real_collect
            with patch("historical_missed_opportunities.collect_discovery",wraps=real_collect) as scanner:
                result=run(args,lambda _:None)
                self.assertEqual(scanner.call_count,3)
                sealed=result["contract"]["original_contract"]["partitions"]["holdout"][0]
                self.assertTrue(all(call.args[0][-1].ts<sealed for call in scanner.call_args_list))
                self.assertFalse(result["selection"]["eligible"])
            args.phase="validate";args.csv=None;args.fresh_csv=str(csv_path);args.confirm_unseen=True
            with self.assertRaisesRegex(ValueError,"no eligible"):run(args,lambda _:None)
            self.assertFalse((out/"validate.json").exists())

if __name__=="__main__":unittest.main()
