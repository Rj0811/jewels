import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from journal import Journal
from test_qualification import criteria
from validation_campaign import run, check_plan


def fixture_plan():
    policy = dict(name="break_even", policy=dict(break_even_at_r=1))
    return dict(symbol="X", tick=1, source_label="synthetic regression fixture",
        research=dict(start=100,end=220,train_seconds=40,test_seconds=40,cost_points=.5,
            target=10,stop=4,horizon=6,max_gap=2,min_samples=1,cadence=1,
            calibration_max_censor_rate=.1,calibration_min_folds=1,entry_latency=.25,max_book_gap=5,min_closed=1),
        paper_config=dict(equity=10000,point_value=1,quantity_step=1,min_quantity=1,max_quantity=10,cost_per_unit=.1),
        criteria=criteria(), reserved_holdout=dict(start=240,end=300), reserved_policy=policy,
        max_trade_gap=5, stress_plan=dict(scenarios=[dict(name="cost",extra_cost_points=.1)],
            bootstrap=dict(block_days=2,min_days=2,min_blocks=2,replicates=100,seed=0)),
        exit_plan=dict(policies=[copy.deepcopy(policy)],train_seconds=40,test_seconds=40,
            embargo_seconds=5,min_train_closed=1,min_test_closed=1,min_improvement_points=0,
            near_best_points=0,max_train_drawdown_account_units=100))


class CampaignTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.db = self.root/"source.sqlite"
        self.out = self.root/"campaign"
        self.plan = fixture_plan()

    def write(self, reset=False):
        with Journal(self.db) as j:
            for t in range(100,301):
                if t==100 or (t==160 and reset):
                    j.append("X","feed_reset",t,dict(reason="session_start" if t==100 else "feed_interrupted"),observed_ts=t)
                j.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)
                j.append("X","book",t,dict(buy=[dict(price=99,size=10)],sell=[dict(price=100,size=10)]),observed_ts=t)

    def test_reserved_interval_isolated_empty_samples_never_pass(self):
        self.write()
        before = self.db.read_bytes()
        result = run(self.db,self.out,self.plan)
        self.assertEqual(result["status"],"insufficient_or_criteria_not_met",result)
        self.assertEqual(result["development_last_observed"],239)
        self.assertEqual(result["stages"]["reserved_holdout"],"not_evaluated")
        self.assertFalse(result["execution_enabled"])
        self.assertFalse(result["live_trading_ready"])
        self.assertFalse(result["provenance_verified"])
        self.assertEqual(before,self.db.read_bytes())
        self.assertFalse((self.out/"reserved_holdout.json").exists())
        with self.assertRaises(FileExistsError):
            run(self.db,self.out,self.plan)

    def test_gated_holdout_uses_full_snapshot_and_fixed_plan(self):
        self.write()
        # Synthetic workflow wiring test: mock successful development evidence only;
        # the reserved comparison still runs actual replay and has no closed samples.
        from research_runner import run as real_run
        def development(path,out,*args,**kwargs):
            r=real_run(path,out,*args,**kwargs)
            r["evidence_gates_met"]=True
            return r
        with patch("research_runner.run",side_effect=development), \
             patch("qualification.qualify",return_value={"offline_criteria_passed":True}), \
             patch("stress_test.run",return_value={"all_scenarios_evaluated":True,"all_bootstraps_evaluated":True,"scenarios":[]}), \
             patch("exit_optimization.run",return_value={"summary":{"all_paired_evaluated":True,"fully_evaluated_development_folds":2,"planned_folds":2}}):
            result=run(self.db,self.out,self.plan)
        self.assertEqual(result["stages"]["reserved_holdout"],"insufficient")
        self.assertEqual(result["status"],"insufficient_or_criteria_not_met")
        import json
        r=json.loads((self.out/"reserved_holdout.json").read_text())
        self.assertEqual([p["name"] for p in r["policies"]],["fixed_baseline","break_even"])
        self.assertEqual(r["settings"]["start"],240)
        self.assertEqual(r["snapshot"]["event_count"],403)

    def test_reset_blocks_before_research(self):
        self.write(reset=True)
        with patch("research_runner.run", side_effect=AssertionError("must not run")):
            result=run(self.db,self.out,self.plan)
        self.assertEqual(result["status"],"blocked")
        self.assertEqual(result["stages"]["readiness"],"blocked")

    def test_overlap_and_unregistered_policy_rejected(self):
        self.plan["reserved_holdout"]["start"]=229
        with self.assertRaises(ValueError):
            check_plan(self.plan)
        self.plan["reserved_holdout"]["start"]=240
        self.plan["reserved_policy"]["name"]="unregistered"
        with self.assertRaises(ValueError):
            check_plan(self.plan)

    def test_missing_source_never_created(self):
        with self.assertRaises(ValueError):
            run(self.db,self.out,self.plan)
        self.assertFalse(self.db.exists())
        self.assertFalse(self.out.exists())


if __name__=="__main__":
    unittest.main()
