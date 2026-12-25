import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen
from unittest.mock import patch

from api import handler
from journal import Journal
from pipeline import Pipeline
from strategy import evaluate as native_evaluate, _evaluate
from test_ablation import evidence_args
from test_walk_forward import candidate, quote
from parameter_sensitivity import parse_plan, evaluate, choose, run, read_report, summarize


def plan():
    baseline=dict(target=10,stop=4,min_delta_fraction=.2,min_depth_imbalance=0,min_stack_count=1,max_event_age=300)
    return dict(baseline=baseline,variants={"lower_delta":dict(baseline,min_delta_fraction=.1),
                                          "more_depth":dict(baseline,min_depth_imbalance=.1)},
                selection_cost_points=0,outcome_cost_points=.5,train_seconds=40,test_seconds=40,
                horizon=6,max_gap=2,cadence=1,min_train_complete=1,min_test_complete=1,
                max_censor_rate=.2,min_span_fraction=.95,min_improvement_points=.1,near_best_points=.1)


def fixture():
    return dict(first_observed=100,last_observed=220,
                parameters={"baseline":[candidate(110),candidate(145),candidate(185)],
                            "lower_delta":[candidate(120),candidate(155),candidate(195)],
                            "more_depth":[candidate(125),candidate(165),candidate(205)]},
                quotes=[quote(111),quote(112,94,95),quote(121),quote(122,110,111),
                        quote(126),quote(127,94,95),quote(146),quote(147,110,111),
                        quote(156),quote(157,94,95),quote(166),quote(167,110,111),
                        quote(186),quote(187,110,111),quote(196),quote(197,110,111),
                        quote(206),quote(207,94,95)])


class ParameterTests(unittest.TestCase):
    def test_validation_preserves_gates_and_bounded_grid(self):
        self.assertEqual(len(parse_plan(plan())),3)
        for key,value in (("min_stack_count",0),("min_delta_fraction",-.1),("max_event_age",301),
                          ("target",5),("min_depth_imbalance",1.1),("omit","no_orderflow_confirmation")):
            p=plan();p["variants"]["lower_delta"][key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):parse_plan(p)
        p=plan();p["variants"]["lower_delta"]=dict(p["baseline"])
        with self.assertRaises(ValueError):parse_plan(p)

    def test_confirmation_knobs_offline_public_unchanged(self):
        args=evidence_args(flow=dict(delta_fraction=.15,buy_stacks=[[1,2,3]],sell_stacks=[]))
        self.assertIsNone(native_evaluate(**args)["candidate"])
        self.assertIsNotNone(_evaluate(**args,min_delta_fraction=.1)["candidate"])
        self.assertIsNone(_evaluate(**args,min_delta_fraction=.1,min_stack_count=2)["candidate"])
        self.assertIsNone(_evaluate(**args,min_delta_fraction=.1,min_depth_imbalance=.3)["candidate"])
        stale=dict(args,quote=dict(bid=99.5,ask=100,ts=114))
        self.assertIsNone(_evaluate(**stale,min_delta_fraction=0)["candidate"])
        with self.assertRaises(TypeError):native_evaluate(**args,min_delta_fraction=.1)
        with self.assertRaises(ValueError):Pipeline("X",1).parameter_snapshot({"bad":{"omit":"no_orderflow_confirmation"}})

    def test_shared_features_and_no_runtime_variant_output(self):
        p=Pipeline("X",.5,profile_seconds=1)
        p.ingest(dict(seq=1,symbol="X",kind="trade",observed_ts=100,exchange_ts=100,payload=dict(price=100,size=1,side="buy")))
        p.ingest(dict(seq=2,symbol="X",kind="book",observed_ts=120,exchange_ts=120,payload=dict(buy=[dict(price=99.5,size=1)],sell=[dict(price=100,size=1)])))
        args=evidence_args(flow=dict(delta_fraction=.15,buy_stacks=[[1,2,3]],sell_stacks=[]))
        with patch("pipeline.classify",return_value=args["regime"]),patch("pipeline.structure",return_value=args["structure"]), \
             patch("pipeline.evidence",return_value=dict(args["evidence"],current=args["flow"])) as e, \
             patch("pipeline.profile",return_value=args["auction"]),patch.object(p.depth,"snapshot",return_value=args["liquidity"]):
            out=p.parameter_snapshot({"baseline":dict(plan()["baseline"],cost_points=0),
                                     "variant":dict(plan()["variants"]["lower_delta"],cost_points=0)})
            self.assertEqual(e.call_count,1)
            self.assertIsNone(out["parameter_candidates"]["baseline"])
            self.assertIsNotNone(out["parameter_candidates"]["variant"])
            self.assertNotIn("parameter_candidates",p.snapshot())

    def test_development_only_selection_and_no_other_holdout(self):
        s=fixture()
        from parameter_sensitivity import assess
        with patch("parameter_sensitivity.assess",wraps=assess) as spy:
            a=evaluate([s],plan(),100,220)
        first=a[0]
        self.assertEqual(first["selection"]["selected"],"lower_delta")
        self.assertEqual(set(first["development"]),{"baseline","lower_delta","more_depth"})
        self.assertLess(first["holdout_delta"]["mean_net_points"],0)
        self.assertTrue(first["deterioration_warning"])
        # First fold: 3 development evaluations followed by exactly 2 holdouts.
        calls=spy.call_args_list
        self.assertEqual([(x.args[1],x.args[2]) for x in calls[:5]],[(100,140)]*3+[(140,180)]*2)
        self.assertEqual(calls[4].args[0][0]["candidates"][0]["observed_ts"],120)
        self.assertNotIn("holdout_variants",first)
        s["quotes"]=[quote(q["ts"],110,111) if q["ts"]==157 else q for q in s["quotes"]]
        b=evaluate([s],plan(),100,220)
        self.assertEqual(first["selection"],b[0]["selection"])
        self.assertNotEqual(first["holdout_delta"],b[0]["holdout_delta"])

    def test_incomplete_development_fallback_and_unavailable_baseline(self):
        eligible=dict(status="evaluated",metrics=dict(mean_net_points=1))
        better=dict(status="evaluated",metrics=dict(mean_net_points=5))
        missing=dict(status="insufficient_sample",metrics=None)
        p=plan()
        self.assertEqual(choose(dict(baseline=eligible,lower_delta=better,more_depth=missing),p)["selected"],"baseline")
        self.assertIsNone(choose(dict(baseline=missing,lower_delta=better,more_depth=eligible),p)["selected"])
        self.assertEqual(choose(dict(baseline=eligible,lower_delta=eligible,more_depth=eligible),p)["selected"],"baseline")

    def test_reset_censors_and_boundary_purge(self):
        s=fixture()
        # First holdout selected signal at 155 has a quote at 156 but
        # reset before the stop at 157. A later segment cannot close it.
        a=dict(first_observed=100,last_observed=156,parameters={k:[c for c in v if c["observed_ts"]<=156] for k,v in s["parameters"].items()},
               quotes=[q for q in s["quotes"] if q["ts"]<=156])
        b=dict(first_observed=156,last_observed=220,parameters={k:[c for c in v if c["observed_ts"]>156] for k,v in s["parameters"].items()},
               quotes=[q for q in s["quotes"] if q["ts"]>156])
        first=evaluate([a,b],plan(),100,220)[0]
        self.assertEqual(first["selection"]["selected"],"lower_delta")
        self.assertEqual(first["holdout_selected"]["metrics"]["censored"],1)
        self.assertIsNone(first["holdout_delta"])
        s["parameters"]["lower_delta"].append(candidate(175))
        s["parameters"]["lower_delta"].sort(key=lambda c:c["observed_ts"])
        first=evaluate([s],plan(),100,220)[0]
        self.assertEqual(first["holdout_selected"]["purged_boundary"],1)


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.path=self.root/"recording.sqlite"
        with Journal(self.path) as j:
            for t in range(100,221):
                if t==100:j.append("X","feed_reset",t,{"reason":"session_start"},observed_ts=t)
                j.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)
                j.append("X","book",t,dict(buy=[dict(price=99,size=1)],sell=[dict(price=100,size=1)]),observed_ts=t)

    def test_real_pipeline_warmup_audit_and_read_only(self):
        before=self.path.read_bytes()
        r=run(self.path,"X",1,plan(),start=100,end=220)
        self.assertEqual(r["status"],"evaluated")
        self.assertEqual(r["summary"]["no_selection_folds"],2)
        self.assertEqual(r["summary"]["paired_folds"],0)
        self.assertFalse(r["execution_enabled"])
        self.assertEqual(before,self.path.read_bytes())
        with Journal(self.path) as j:
            j.append("X","book",221,dict(buy=[dict(price=100,size=1)],sell=[dict(price=99,size=1)]),observed_ts=221)
        r=run(self.path,"X",1,plan(),start=100,end=220)
        self.assertEqual(r["status"],"audit_blocked")

    def test_saved_http_projection_and_tampered_selection(self):
        r=run(self.path,"X",1,plan(),start=100,end=220)
        folds=evaluate([fixture()],plan(),100,220)
        r.update(folds=folds,summary=summarize(folds))
        path=self.root/"parameter-sensitivity.json";path.write_text(json.dumps(r))
        self.assertEqual(read_report(path,"X")["status"],"ready")
        self.assertEqual(read_report(path,"Y")["status"],"unavailable")
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.path,"X",production_dir=self.root))
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        try:
            base=f"http://127.0.0.1:{server.server_port}"
            with urlopen(base+"/parameter-sensitivity?file=ignored",timeout=5) as response:
                self.assertEqual(json.load(response)["status"],"ready")
            with urlopen(base,timeout=5) as response:
                self.assertIn(b'id="sensitivityFolds"',response.read())
        finally:
            server.shutdown();server.server_close();t.join()
        r["folds"][0]["selection"]["selected"]="more_depth"
        path.write_text(json.dumps(r))
        self.assertEqual(read_report(path,"X")["status"],"unavailable")

if __name__=="__main__":
    unittest.main()
