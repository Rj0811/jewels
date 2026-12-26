import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from historical_import import iso
from historical_execution import simulate,POLICIES,BASELINE
from historical_refinement_execution import simulate_refined
from historical_backtest import parser as old_parser,run as old_run
from historical_refinement import (CATALOG,PLAN,evaluate,checks,selection,validation,parser,run,
    prior_reports,validate_artifact,normalized_revision,original_revisions,blocks)
from historical_diagnostics import diagnose_policy
from historical_reporting import report
from test_historical_backtest import bar,candidate,BASE

CFG=dict(tick=.01,cost_points=.1,stress_cost_points=.2,fixed_stop_points=1,horizon_minutes=2,min_complete=30)
ARGS=dict(end=BASE+6000,tick=.01,cost=.1,fixed_stop=1,horizon=2)

def c(i,**kw):
    return dict(candidate(i),setup=dict(formed_ts=BASE-60,zone_low=99,zone_high=100),volume_ratio=1.3,**kw)

class ExecutionTests(unittest.TestCase):
    def test_original_execution_preserved(self):
        for rows in ([bar(0),bar(1,h=103,l=98),bar(2)], [bar(0),bar(1,h=101.5,l=99.5,c=101),bar(2,o=101,h=102.1,l=100.5,c=102)],
                     [bar(0),bar(1),bar(3)], [bar(0),bar(1),bar(2,o=97,h=98,l=96,c=97)]):
            for name,p in POLICIES.items():
                self.assertEqual(simulate(rows,0,c(0),p,**ARGS),simulate_refined(rows,0,c(0),p,**ARGS),name)
    def test_wider_stop_and_entry_cost_filters(self):
        rows=[bar(0),bar(1,h=100.5,l=98.75,c=100),bar(2,h=103.2,l=99.5,c=103)]
        a=simulate_refined(rows,0,c(0),CATALOG["structure_2r_control"],**ARGS)
        b=simulate_refined(rows,0,c(0),CATALOG["structure_2r_wider_stop"],**ARGS)
        self.assertEqual(a["reason"],"stop");self.assertEqual(b["reason"],"target")
        self.assertAlmostEqual(b["risk_points"],1.5)
        self.assertEqual(simulate_refined(rows,0,c(0),CATALOG["pool_risk_cost_10"],**dict(ARGS,selection_cost=.2))["reason"],"risk_too_small_relative_to_cost")
        r=simulate_refined([bar(0),bar(1,o=101,h=102,l=100,c=101),bar(2)],0,c(0),CATALOG["pool_adverse_entry_025r"],**ARGS)
        self.assertEqual(r["reason"],"adverse_entry_gap")
    def test_delayed_protection_stops_only_after_closed_confirmation(self):
        rows=[bar(0),bar(1,h=101.4,l=99.5,c=101.1),bar(2,o=101.1,h=102.1,l=99.8,c=102)]
        original=simulate_refined(rows,0,c(0),CATALOG["partial_control"],**ARGS)
        delayed=simulate_refined(rows,0,c(0),CATALOG["partial_delayed_three_bar"],**ARGS)
        self.assertEqual(original["reason"],"stop");self.assertEqual(delayed["reason"],"target")
        self.assertAlmostEqual(delayed["net_points"],1.4)
        self.assertEqual(original["ambiguous_candles"],1)
    def test_repeat_cooldown_zone_and_common_boundary(self):
        rows=[bar(i,h=105,l=99.5) for i in range(20)]
        signals=[(i,c(i)) for i in (0,2,4,18)]
        end=BASE+20*60
        base=evaluate(rows,signals,CATALOG[BASELINE],CFG,end)
        repeat=evaluate(rows,signals,CATALOG["pool_deduplicate_setup"],CFG,end)
        cooldown=evaluate(rows,signals,CATALOG["pool_cooldown_15m"],CFG,end)
        self.assertEqual(base["metrics"]["complete"],3)
        self.assertEqual(repeat["skips"]["repeat_setup"],2)
        self.assertEqual(cooldown["skips"]["side_cooldown"],2)
        self.assertEqual(base["skips"]["common_boundary_purge"],1)
        self.assertEqual(repeat["skips"]["common_boundary_purge"],1)
        signals=[(0,dict(c(0),zone="BPR"))]
        self.assertEqual(evaluate(rows,signals,CATALOG["pool_avoid_bpr"],CFG,end)["skips"]["zone_excluded"],1)
    def test_stress_paths_and_diagnostics(self):
        rows=[bar(i,h=105,l=99.5) for i in range(20)]
        p=evaluate(rows,[(0,c(0)),(3,c(3))],CATALOG[BASELINE],CFG,BASE+20*60,details=True)
        self.assertEqual(p["metrics"]["complete"],2)
        self.assertAlmostEqual(p["metrics"]["net_points"]-p["stress_metrics"]["net_points"],.2)
        orig=report(p["trades"],p["skips"],p["signals"],[])
        d=diagnose_policy(orig,.1)
        self.assertEqual(d["same_setup_proxy_groups"],1)
        self.assertEqual(d["repeated_setup_proxy_entries"],1)
        self.assertAlmostEqual(d["total_modeled_cost_points"],.2)

def metric(r,points,dd=10,n=40):
    return dict(total=n,complete=n,censored=0,mean_net_r=r,net_points=points,completed_max_drawdown_r=dd,positive_days=5)

def row(r,points,stress=None,dd=10):
    return dict(metrics=metric(r,points,dd),stress_metrics=metric(r if stress is None else stress,points,dd))

def fold(winner=None,fail=False):
    policies={name:row(-.1,-4) for name in CATALOG}
    if winner:policies[winner]=row(.3 if not fail else -.1,10 if not fail else -4,dd=5)
    return dict(policies=policies)

class GateTests(unittest.TestCase):
    def test_same_rule_must_pass_all_folds(self):
        name="pool_avoid_bpr"
        s=selection([fold(name),fold(name),fold(name,True)],CFG)
        self.assertFalse(s["eligible"])
        s=selection([fold(name),fold(name),fold(name)],CFG)
        self.assertEqual(s["selected"],name)
        self.assertTrue(validation([fold(name),fold(name)],name,CFG)["passes"])
        self.assertFalse(validation([fold(name),fold(name,True)],name,CFG)["passes"])
    def test_stress_drawdown_and_sample_gate(self):
        base=row(-.1,-4)
        self.assertFalse(checks(row(.2,10,stress=-.1),base,CFG)["stress_positive"])
        self.assertFalse(checks(row(.2,10,dd=11),base,CFG)["drawdown"])
        small=row(.2,10);small["metrics"]["complete"]=29
        self.assertFalse(checks(small,base,CFG)["sample"])
    def test_normalized_original_revision_accepts_windows(self):
        self.assertEqual(len(original_revisions()),2)
        self.assertEqual(len(normalized_revision()),64)

class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.source=self.root/"input.csv";self.prior=self.root/"prior";self.out=self.root/"out"
        with self.source.open("w",newline="") as f:
            w=csv.writer(f);w.writerow(["timestamp","open","high","low","close","volume"])
            for i in range(120):w.writerow([iso(BASE+i*60),100,100.5,99.5,100,1])
        for phase in ("development","validation"):
            a=old_parser().parse_args(["--csv",str(self.source),"--timestamp-convention","open","--provider","test","--volume-kind","unknown",
                "--tick",".01","--cost-points",".1","--stress-cost-points",".2","--fixed-stop-points","1",
                "--horizon-minutes","1","--phase",phase,"--out-dir",str(self.prior)])
            old_run(a,lambda _:None)
    def args(self,phase,confirm=False):
        argv=["--prior-dir",str(self.prior),"--out-dir",str(self.out),"--csv",str(self.source),"--phase",phase]
        if confirm:argv.append("--confirm-unseen")
        return parser().parse_args(argv)
    def test_explore_no_holdout_and_no_overwrite(self):
        prior_reports(self.prior)
        with patch("historical_refinement.collect",return_value=([],dict(signals=0))) as scanner:
            r=run(self.args("explore"),lambda _:None)
            self.assertEqual(scanner.call_count,3)
            d,v,_=prior_reports(self.prior)
            self.assertEqual([x.args[1:3] for x in scanner.call_args_list],[tuple(x) for x in blocks(d["contract"])["explore"]])
            self.assertFalse(r["selection"]["eligible"])
            self.assertFalse(r["execution_enabled"])
            with self.assertRaisesRegex(ValueError,"confirm"):run(self.args("validate"),lambda _:None)
            with self.assertRaisesRegex(ValueError,"sealed"):run(self.args("validate",True),lambda _:None)
            self.assertEqual(scanner.call_count,3)
            with self.assertRaisesRegex(ValueError,"already exists"):run(self.args("explore"),lambda _:None)
    def test_frozen_workflow_runs_only_selected_and_baseline(self):
        name="pool_avoid_bpr"
        def fake_evaluate(rows,signals,policy,cfg,end,details=False):
            # Synthetic metrics, not market evidence; maintain cost-stress path
            # arithmetic and sufficient samples to exercise the locking path.
            favorable=policy==CATALOG[name]
            normal=metric(.3 if favorable else -.1,20 if favorable else -4,dd=5 if favorable else 10,n=40)
            stress=metric(.2 if favorable else -.2,normal["net_points"]-4,dd=5 if favorable else 10,n=40)
            for m in (normal,stress):m.update(wins=25,losses=15,breakeven=0,completed_days=5)
            return dict(metrics=normal,stress_metrics=stress,signals=40,skips={})
        with patch("historical_refinement.collect",return_value=([],dict(signals=40))) as scanner,patch("historical_refinement.evaluate",side_effect=fake_evaluate) as ev:
            r=run(self.args("explore"),lambda _:None)
            self.assertEqual(r["selection"]["selected"],name)
            count=ev.call_count
            v=run(self.args("validate",True),lambda _:None)
            self.assertEqual(scanner.call_count,5)
            self.assertEqual(ev.call_count-count,4)
            self.assertTrue(v["validation"]["passes"])
            self.assertTrue(all(set(f["policies"])=={BASELINE,name} for f in v["folds"]))
            self.assertEqual(v["selection"],r["selection"])
    def test_source_change_and_consumed_holdout_refused(self):
        with self.source.open("a") as f:f.write(f"{iso(BASE+120*60)},100,101,99,100,1\n")
        with self.assertRaisesRegex(ValueError,"source hash"):run(self.args("explore"),lambda _:None)
        (self.prior/"holdout.json").write_text("{}")
        with self.assertRaisesRegex(ValueError,"already exists"):prior_reports(self.prior)
    def test_diagnostics_without_csv(self):
        a=self.args("diagnose");a.csv=None
        r=run(a,lambda _:None)
        self.assertFalse(r["execution_enabled"]);self.assertTrue((self.out/"diagnose.json").is_file())

if __name__=="__main__":unittest.main()
