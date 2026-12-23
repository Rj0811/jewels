import json
import tempfile
from pathlib import Path
import unittest

from performance import closed_metrics,observed_day_metrics
from qualification import (check_thresholds,qualify,read_report,_walk,_regime,_forward,
                           _expected_experiment,load_bundle)
from research_runner import run,REPORT_FILES
from journal import Journal
from test_walk_forward import evaluate,fixture


def criteria():
    # Small deterministic fixture thresholds, not deployment recommendations.
    return dict(walk=dict(min_completed=1,min_folds=1,min_target_rate_lower=0,
                          max_censor_rate=1,min_expectancy_points=0,min_profit_factor=1,
                          max_drawdown_points=100,min_positive_fold_fraction=0),
                calibration=dict(min_scored=1,min_forecast_coverage=0,max_brier=1,max_ece=1),
                regime=dict(required_regimes=["bullish_trend"],min_completed=1,
                            min_expectancy_points=0,max_unknown_fraction=0),
                paper=dict(min_closed=1,min_observed_days=1,min_target_rate=0,min_expectancy_points=0,
                           min_profit_factor=1,max_drawdown_account_units=1000,
                           min_positive_day_fraction=0,min_objective_day_fraction=0))


class QualificationTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.db=self.root/"recording.sqlite"
        self.out=self.root/"bundle"
        self.config=dict(equity=10000,point_value=1,quantity_step=1,min_quantity=1,max_quantity=10,cost_per_unit=.1)
        self.settings=dict(start=100,end=220,train_seconds=40,test_seconds=40,horizon=6,
                           max_gap=2,cost_points=.5,min_samples=1,cadence=5,target=10,stop=4,
                           tick=1,entry_latency=.25,max_book_gap=5,paper_config=self.config)

    def bundle(self):
        with Journal(self.db) as j:
            for t in range(100,221):
                j.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)
                j.append("X","book",t,dict(buy=[dict(price=99,size=10)],sell=[dict(price=100,size=10)]),observed_ts=t)
        run(self.db,self.out,"X",1,self.config,start=100,end=220,train_seconds=40,test_seconds=40,
            horizon=6,max_gap=2,cost_points=.5,min_samples=1,cadence=5,target=10,stop=4,
            min_closed=1,calibration_min_folds=1)

    def test_actual_bundle_empty_sample_never_qualified(self):
        self.bundle()
        r=qualify(self.out,"X",criteria())
        self.assertFalse(r["qualification_passed"])
        self.assertFalse(r["offline_criteria_passed"])
        self.assertEqual(r["stages"]["forward_paper"]["status"],"insufficient")
        self.assertEqual(r["stages"]["offline_paper"]["metrics"]["closed_trades"],0)
        self.assertIsNone(r["stages"]["walk"]["metrics"]["expectancy_points"])
        self.assertFalse(r["execution_enabled"])
        self.assertIsNone(r["live_probability"])
        self.assertFalse(r["live_trading_ready"])

    def test_bundle_byte_tampering_and_wrong_symbol(self):
        self.bundle()
        with self.assertRaises(ValueError):
            load_bundle(self.out,"Y")
        with (self.out/REPORT_FILES["walk_forward"]).open("ab") as f:
            f.write(b" ")
        with self.assertRaises(ValueError):
            qualify(self.out,"X",criteria())

    def test_criteria_missing_invalid_unknown_or_boolean(self):
        c=criteria()
        del c["walk"]["min_completed"]
        with self.assertRaises(ValueError):
            check_thresholds(c)
        c=criteria()
        c["paper"]["min_closed"]=True
        with self.assertRaises(ValueError):
            check_thresholds(c)
        c=criteria()
        c["regime"]["required_regimes"]=["unknown"]
        with self.assertRaises(ValueError):
            check_thresholds(c)

    def test_holdout_lower_bound_counts_censored_as_not_target(self):
        e=evaluate([fixture()],min_samples=1)
        stage,_=_walk(dict(eligible=True,evaluation=e),criteria()["walk"],self.settings)
        self.assertEqual(stage["metrics"]["target_rate_lower_all_attempts"],2/3)
        # Remove one target's later executable quote; that attempt is censored.
        s=fixture()
        s["quotes"]=[q for q in s["quotes"] if q["ts"] not in (206,207)]
        e=evaluate([s],min_samples=1)
        stage,_=_walk(dict(eligible=True,evaluation=e),criteria()["walk"],self.settings)
        self.assertLess(stage["metrics"]["target_rate_lower_all_attempts"],stage["metrics"]["target_rate_completed"])

    def test_wilson_interval_is_descriptive_and_unknown_regime_not_qualified(self):
        e=evaluate([fixture()],min_samples=1)
        r=_regime(e,criteria()["regime"])
        self.assertEqual(r["metrics"]["unknown_attempt_fraction"],1)
        self.assertEqual(r["status"],"fail")

    def test_closed_metrics_profit_factor_drawdown_and_zero_loss(self):
        rows=[dict(candidate_id=str(i),exit_ts=i,net_points=p,net=p*2,
                   reason="target" if p>0 else "stop") for i,p in enumerate((10,-5,-2,6),1)]
        r=closed_metrics(rows)
        self.assertAlmostEqual(r["profit_factor_account_units"],16/7)
        self.assertEqual(r["closed_equity_drawdown_account_units"],14)
        self.assertEqual(r["target_rate"],.5)
        self.assertIsNone(closed_metrics(rows[:1])["profit_factor_account_units"])
        self.assertIsNone(closed_metrics([])["mean_net_points"])
        with self.assertRaises(ValueError):
            closed_metrics([rows[0],rows[0]])

    def test_observed_days_denominator_includes_no_exit_days(self):
        days=[dict(book_observations=10,closed_trades=1,net_points=10),
              dict(book_observations=5,closed_trades=0,net_points=0)]
        r=observed_day_metrics(days,10)
        self.assertEqual(r["positive_day_fraction"],.5)
        self.assertEqual(r["objective_day_fraction"],.5)

    def test_forward_separation_config_and_halt_gates(self):
        m=dict(closed_trades=2,observed_book_days=2,target_rate=.5,mean_net_points=1,
               profit_factor_account_units=2,closed_equity_drawdown_account_units=1,
               positive_day_fraction=.5,objective_day_fraction=.5,exits_on_unobserved_days=0)
        report=dict(sessions=[dict(started_at=300,clean_end=True,recovered_open_position=False,
                        prior_session_unclosed=False,experiment_id=_expected_experiment(self.settings))],
                    audit=dict(sqlite_ok=True,counts=dict(book=10,trade=10),issues={}),
                    qualification_metrics=m,supervisor=dict(status="stopped"),open_position=None,
                    paper_events_outside_confirmed_sessions=0)
        self.assertEqual(_forward(report,self.settings,criteria()["paper"],220)["status"],"pass")
        self.assertEqual(_forward(report,self.settings,criteria()["paper"],310)["status"],"fail")
        report["sessions"][0]["experiment_id"]="different"
        self.assertEqual(_forward(report,self.settings,criteria()["paper"],220)["status"],"fail")
        report["sessions"][0]["experiment_id"]=_expected_experiment(self.settings)
        report["supervisor"]["status"]="halted"
        self.assertEqual(_forward(report,self.settings,criteria()["paper"],220)["status"],"fail")

    def test_saved_report_rejects_forged_pass(self):
        self.bundle()
        r=qualify(self.out,"X",criteria())
        path=self.root/"qual.json"
        path.write_text(json.dumps(r))
        self.assertEqual(read_report(path,"X")["status"],"loaded")
        r["qualification_passed"]=True
        path.write_text(json.dumps(r))
        self.assertEqual(read_report(path,"X")["status"],"unavailable")

    def test_actual_forward_session_fingerprint_and_api_loading(self):
        from forward_supervisor import forward_report
        from paper import Paper
        from paper_replay import parse_config
        from runtime import Runtime
        from api import handler
        from http.server import ThreadingHTTPServer
        from urllib.request import urlopen
        import threading
        db=self.root/"forward.sqlite"
        with Journal(db) as j:
            r=Runtime(j,"X",1,paper=Paper(j,"X",**parse_config(self.config)),target=10,stop=4,supervised=True)
            r.supervisor.start(300)
            j.append("X","trade",301,dict(price=100,size=1,side="buy"),observed_ts=301)
            r.handle(dict(symbol="X",type="l2_orderbook",timestamp=301,
                          buy=[dict(price=99,size=10)],sell=[dict(price=100,size=10)]),301)
            r.supervisor.heartbeat(302)
            r.supervisor.finish(303)
        f=forward_report(db,"X",now=304)
        self.assertEqual(f["sessions"][0]["experiment_id"],_expected_experiment(self.settings))
        self.assertTrue(f["sessions"][0]["clean_end"])
        self.assertEqual(f["qualification_metrics"]["observed_book_days"],1)
        self.bundle()
        result=qualify(self.out,"X",criteria(),db)
        self.assertFalse(result["qualification_passed"])
        path=self.root/"qual.json"
        path.write_text(json.dumps(result))
        self.assertEqual(read_report(path,"X","different")["status"],"unavailable")
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.db,"X",qualification_path=path,
                    qualification_manifest_sha=result["source_manifest_sha256"]))
        th=threading.Thread(target=server.serve_forever,daemon=True)
        th.start()
        try:
            with urlopen("http://127.0.0.1:"+str(server.server_port)+"/qualification?file=ignored",timeout=3) as response:
                self.assertEqual(json.load(response)["status"],"loaded")
        finally:
            server.shutdown()
            server.server_close()
            th.join()
