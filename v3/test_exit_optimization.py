import json
import tempfile
import unittest
from threading import Thread
from urllib.request import urlopen
from http.server import ThreadingHTTPServer
from api import handler
from pathlib import Path
from unittest.mock import patch
from journal import Journal
from regime import Bar
from position_management import confirmed_swing,parse_experiment
from test_position_management import ledger,enter,observe
from test_paper import candidate,quote
from test_position_management import book
import test_paper_replay
from exit_optimization import settings,fold_plan,choose,coverage,run,read_report,BASELINE

def plan(**kw):
    d=dict(policies=[dict(name="be",policy=dict(break_even_at_r=1))],
           train_seconds=8,test_seconds=8,embargo_seconds=1,min_train_closed=1,min_test_closed=1,
           min_improvement_points=.1,near_best_points=.25,max_train_drawdown_account_units=500)
    d.update(kw)
    return d

def row(score,status="evaluated",dd=0):
    return dict(status=status,metrics=dict(mean_net_points=score,closed_equity_drawdown_account_units=dd,
                                           net_account_units=score*10,closed_trades=1))

class SwingTests(unittest.TestCase):
    def bars(self):
        lows=[99,98,96,98,100,101,102]
        return [Bar(60*i,x+2,x+4,x,x+3) for i,x in enumerate(lows)]
    def test_confirmation_freshness_and_gap(self):
        b=self.bars()
        self.assertIsNone(confirmed_swing(b,299,"BUY",1,1))
        swing=confirmed_swing(b,360,"BUY",1,1)
        self.assertEqual(swing,dict(stop=95,pivot_ts=120,confirmed_ts=300))
        self.assertIsNone(confirmed_swing(b,480,"BUY",1,1))
        self.assertIsNone(confirmed_swing(b[:2]+b[3:],420,"BUY",1,1))
    def test_confirmed_swing_stop_only_tightens(self):
        # A low above the original stop becomes confirmed after entry.
        b=[Bar(60*i,x+2,x+4,x,x+3) for i,x in enumerate([104,103,101,103,104,105])]
        pcy=parse_experiment(dict(confirmed_swing_at_r=1,swing_buffer_ticks=1))
        with Journal(":memory:") as j:
            p=ledger(j,pcy);enter(p)
            p.closed_bars=b
            observe(p,360,106,107)
            self.assertEqual(p.position["stop"],100)
            self.assertEqual(p.position["management"]["confirmed_swing"]["confirmed_ts"],300)
            p.closed_bars=[]
            observe(p,361,106,107)
            self.assertEqual(p.position["stop"],100)
    def test_regime_policy_frozen_and_recovered(self):
        policy=parse_experiment({"default":{},"overrides":{"balanced":{"break_even_at_r":1}}})
        with Journal(":memory:") as j:
            p=ledger(j,policy)
            c=dict(candidate(),entry_regime="balanced")
            self.assertTrue(p.consider(c,quote(100,99,100),100,book=book(99,100))["allowed"])
            p=ledger(j,policy)
            self.assertEqual(p.position["management"]["entry_regime"],"balanced")
            observe(p,101,105,106)
            self.assertEqual(p.position["stop"],100)
            with self.assertRaises(ValueError):
                ledger(j,parse_experiment({"default":{},"overrides":{"balanced":{"break_even_at_r":2}}}))
    def test_unknown_regime_fallback(self):
        policy=parse_experiment({"default":{},"overrides":{"balanced":{"break_even_at_r":1}}})
        with Journal(":memory:") as j:
            p=ledger(j,policy);enter(p)
            observe(p,101,105,106)
            self.assertEqual(p.position["stop"],95)

class OptimizationTests(unittest.TestCase):
    def test_fold_boundaries_and_validation(self):
        p=plan()
        settings(p)
        f=fold_plan(100,130,p)
        self.assertEqual(len(f),2)
        self.assertEqual(f[0]["development_end"],108)
        self.assertEqual(f[0]["holdout_start"],109)
        self.assertEqual(f[1]["holdout_start"],f[0]["holdout_end"])
        with self.assertRaises(ValueError):
            settings(plan(min_improvement_points=float("nan")))
        with self.assertRaises(ValueError):
            fold_plan(100,105,p)
    def test_development_selection_and_sensitivity(self):
        p=plan()
        result=choose({BASELINE:row(1),"be":row(1.2),"other":row(1.25)},p)
        self.assertEqual(result["selected"],"other")
        self.assertEqual(result["sensitivity"]["eligible_policy_count"],3)
        self.assertEqual(choose({BASELINE:row(1),"be":row(4,dd=501)},p)["selected"],BASELINE)
        self.assertEqual(choose({BASELINE:row(1),"be":row(4,status="insufficient")},p)["selected"],BASELINE)
        self.assertIsNone(choose({BASELINE:row(1,status="insufficient"),"be":row(4)},p)["selected"])
    def test_holdout_selection_is_frozen_and_degradation_flagged(self):
        fixture=test_paper_replay.PaperReplayTests();fixture.setUp()
        try:
            fixture.write()
            calls=[]
            def fake(path,symbol,tick,config,policy,start,end,min_closed,common,quality):
                calls.append((start,end,policy.break_even_at_r))
                return row(2 if policy.break_even_at_r and start==100 else -1 if policy.break_even_at_r else 1)
            with patch("exit_optimization.evaluate",side_effect=fake):
                report=run(fixture.path,"X",1,test_paper_replay.config(),plan(),start=100,end=120,target=10,stop=4,cadence=1)
            f=report["folds"][0]
            self.assertEqual(f["selection"]["selected"],"be")
            self.assertEqual(calls,[(100,108,0),(100,108,1),(109,117,0),(109,117,1)])
            self.assertTrue(f["overfit_warning"])
            self.assertEqual(report["summary"]["mean_fold_holdout_delta_points"],-2)
            p=fixture.path.with_name("report.json");p.write_text(json.dumps(report))
            self.assertEqual(read_report(p,"X")["status"],"ready")
            server=ThreadingHTTPServer(("127.0.0.1",0),handler(fixture.path,"X",optimization_path=p))
            thread=Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/optimization?file=ignored") as response:
                    data=json.load(response)
                self.assertEqual(data["status"],"ready")
                self.assertFalse(data["execution_enabled"])
            finally:
                server.shutdown();server.server_close();thread.join()
            self.assertEqual(read_report(p,"Y")["status"],"unavailable")
            report["folds"][0]["selection"]["selected"]=BASELINE;p.write_text(json.dumps(report))
            self.assertEqual(read_report(p,"X")["status"],"unavailable")
        finally:
            fixture.doCleanups()
    def test_actual_replay_and_read_only(self):
        fixture=test_paper_replay.PaperReplayTests();fixture.setUp()
        try:
            fixture.write()
            before=fixture.path.read_bytes()
            with patch("paper_replay.Pipeline",test_paper_replay.FakePipeline):
                report=run(fixture.path,"X",1,test_paper_replay.config(),plan(),start=100,end=120,target=10,stop=4,cadence=1)
            self.assertEqual(report["folds"][0]["development"][BASELINE]["status"],"evaluated")
            self.assertEqual(report["folds"][0]["holdout_baseline"]["status"],"insufficient")
            self.assertIsNone(report["summary"]["mean_fold_holdout_delta_points"])
            self.assertFalse(report["execution_enabled"])
            self.assertEqual(fixture.path.read_bytes(),before)
        finally:
            fixture.doCleanups()
    def test_gap_and_reset_coverage_gates(self):
        fixture=test_paper_replay.PaperReplayTests();fixture.setUp()
        try:
            fixture.write(gap=True)
            self.assertFalse(coverage(fixture.path,"X",100,120,5)["adequate"])
            with Journal(fixture.path) as j:
                j.append("X","feed_reset",119,{"reason":"feed_interrupted"},observed_ts=119)
            self.assertGreater(coverage(fixture.path,"X",100,120,5)["interior_resets"],0)
        finally:
            fixture.doCleanups()

if __name__=="__main__":
    unittest.main()
