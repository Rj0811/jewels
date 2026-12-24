import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

from api import handler
import stress_test as stress
import test_paper_replay


def plan(*scenarios):
    return dict(scenarios=list(scenarios),bootstrap=dict(block_days=2,min_days=3,min_blocks=2,replicates=100,seed=12))


class StressTests(unittest.TestCase):
    def setUp(self):
        self.case=test_paper_replay.PaperReplayTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.write()
        self.path=self.case.path
        self.cfg=test_paper_replay.config()
        self.settings=dict(start=100,end=120,target=10,stop=4,cadence=1,min_closed=1)

    def run_stress(self,*scenarios,**kw):
        with patch("paper_replay.Pipeline",test_paper_replay.FakePipeline):
            return stress.run(self.path,"X",1,self.cfg,plan(*scenarios),
                work_dir=self.path.parent,**dict(self.settings,**kw))

    def test_baseline_reproduces_existing_simulator_and_is_read_only(self):
        before=self.path.read_bytes()
        native=self.case.simulate()["validation"]
        r=self.run_stress(dict(name="cost",extra_cost_points=.1))
        base,cost=r["scenarios"]
        self.assertEqual(base["status"],"evaluated")
        self.assertEqual(base["metrics"]["closed_trades"],native["performance"]["closed_trades"])
        self.assertAlmostEqual(base["metrics"]["net_account_units"],native["performance"]["net_account_units"])
        self.assertLess(cost["metrics"]["net_account_units"],base["metrics"]["net_account_units"])
        self.assertAlmostEqual(cost["delta_vs_baseline"]["net_account_units"],cost["metrics"]["net_account_units"]-base["metrics"]["net_account_units"])
        self.assertEqual(before,self.path.read_bytes())
        self.assertFalse(r["execution_enabled"])
        self.assertIsNone(r["live_probability"])
        self.assertFalse(r["all_bootstraps_evaluated"])

    def test_spread_and_depth_deny_original_candidate(self):
        r=self.run_stress(dict(name="wide",spread_ticks_per_side=1),dict(name="thin",depth_fraction=.01))
        self.assertEqual(r["scenarios"][0]["metrics"]["closed_trades"],1)
        for s in r["scenarios"][1:]:
            self.assertEqual(s["status"],"insufficient")
            self.assertEqual(s["metrics"]["closed_trades"],0)
            self.assertGreater(s["counts"]["risk_denials"],0)
            self.assertIsNone(s["delta_vs_baseline"])

    def test_latency_and_invalid_scenario_are_independent(self):
        r=self.run_stress(dict(name="slow",entry_latency_add_seconds=1,exit_latency_add_seconds=1),
            dict(name="too-slow",entry_latency_add_seconds=5),dict(name="too-costly",extra_cost_points=10))
        self.assertEqual(r["scenarios"][0]["status"],"evaluated")
        self.assertEqual(r["scenarios"][1]["status"],"evaluated")
        self.assertEqual(r["scenarios"][2]["status"],"infeasible")
        self.assertEqual(r["scenarios"][3]["status"],"infeasible")
        self.assertFalse(r["all_scenarios_evaluated"])

    def test_book_transformation_no_mutation_and_dynamic_cost(self):
        s=stress.parse_plan(plan(dict(name="joint",spread_ticks_per_side=2,depth_fraction=.5,
                                          extra_cost_points=.2,extra_slippage_points=.1)))[0][0]
        b=dict(buy=[dict(price=99,size=10)],sell=[dict(price=100,size=20)])
        self.assertEqual(stress.adverse_book(b,.5,s),dict(buy=[dict(price=98,size=5)],sell=[dict(price=101,size=10)]))
        self.assertEqual(b["buy"][0]["price"],99)
        c,latency=stress.scenario_config(test_paper_replay.config(linear_fee_rate=.001,
            verified_linear_quote_settlement=True,slippage_points=.1),.25,s)
        self.assertAlmostEqual(c["cost_per_unit"],.4)
        self.assertAlmostEqual(c["slippage_points"],.4)
        self.assertEqual(latency,.25)

    def test_bootstrap_constant_outcomes_and_seed(self):
        b=plan(dict(name="x",extra_cost_points=.1))["bootstrap"]
        days=[dict(day="2026-01-0"+str(i),book_observations=10,net_account_units=5) for i in range(1,5)]
        a=stress.block_bootstrap(days,**b)
        self.assertEqual(a,stress.block_bootstrap(days,**b))
        self.assertEqual(a["status"],"evaluated")
        self.assertEqual(a["net_total_p05"],20)
        self.assertEqual(a["daily_close_drawdown_p95"],0)
        days[1]["net_account_units"]=-5
        c=stress.block_bootstrap(days,**b)
        self.assertEqual(c,stress.block_bootstrap(days,**b))
        self.assertGreater(c["daily_close_drawdown_p95"],0)

    def test_bootstrap_never_bridges_missing_days(self):
        b=plan(dict(name="x",extra_cost_points=.1))["bootstrap"]
        days=[dict(day="2026-01-0"+str(i),book_observations=1,net_account_units=0) for i in (1,2,4)]
        a=stress.block_bootstrap(days,**b)
        self.assertEqual(a["status"],"insufficient")
        self.assertEqual(a["covered_days"],2)
        self.assertNotIn("net_total_p05",a)

    def test_plan_rejects_duplicate_names_noop_and_nonadverse_changes(self):
        for rows in ((dict(name="baseline",extra_cost_points=1),),
                     (dict(name="noop"),),(dict(name="negative",extra_cost_points=-1),),
                     (dict(name="deep",depth_fraction=2),),
                     (dict(name="same",extra_cost_points=1),dict(name="same",extra_cost_points=2))):
            with self.subTest(rows=rows),self.assertRaises(ValueError):
                stress.parse_plan(plan(*rows))

    def test_report_api_and_tampered_status(self):
        r=self.run_stress(dict(name="thin",depth_fraction=.01))
        path=self.path.parent/"stress.json"
        path.write_text(json.dumps(r))
        self.assertEqual(stress.read_report(path,"X")["status"],"loaded")
        self.assertEqual(stress.read_report(path,"Y")["status"],"unavailable")
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.path,"X",stress_path=path))
        th=threading.Thread(target=server.serve_forever,daemon=True)
        th.start()
        try:
            with urlopen("http://127.0.0.1:"+str(server.server_port)+"/stress?file=ignored",timeout=3) as response:
                self.assertEqual(json.load(response)["status"],"loaded")
        finally:
            server.shutdown()
            server.server_close()
            th.join()
        r["all_scenarios_evaluated"]=True
        path.write_text(json.dumps(r))
        self.assertEqual(stress.read_report(path,"X")["status"],"unavailable")

    def test_snapshot_is_fixed_when_recorder_appends(self):
        from journal import Journal
        with Journal(self.path) as writer:
            def progress(msg):
                if msg=="Running baseline":
                    writer.append("X","trade",121,dict(price=101,size=1,side="buy"),observed_ts=121)
            with patch("paper_replay.Pipeline",test_paper_replay.FakePipeline):
                r=stress.run(self.path,"X",1,self.cfg,plan(dict(name="cost",extra_cost_points=.1)),
                    work_dir=self.path.parent,progress=progress,**self.settings)
            self.assertEqual(r["audit"]["last_observed"],120)
            self.assertEqual(r["scenarios"][1]["status"],"evaluated")
            self.assertEqual(list(writer.replay("X"))[-1]["observed_ts"],121)

    def test_unresolved_position_has_no_bootstrap_or_compared_return(self):
        r=self.run_stress(dict(name="exit-delay",exit_latency_add_seconds=3),end=106)
        s=r["scenarios"][1]
        self.assertEqual(s["status"],"incomplete")
        self.assertIsNotNone(s["open_position"])
        self.assertEqual(s["bootstrap"]["status"],"insufficient")
        self.assertIsNone(s["delta_vs_baseline"])
