import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

from api import handler
from journal import Journal
from strategy_allocation import assess, correlation, evaluate, fold_plan, read_report, run, validate_plan
from test_signal_quality import signal, book

TREND = "trend_pullback_candidate"
SWEEP = "sweep_reversal"
BREAK = "breakout_expansion_candidate"


def plan():
    return dict(allocations={"sweep_only": {SWEEP: None}, "trend_only": {TREND: None},
                             "regime_trend": {TREND: ["bullish_trend"]}},
                min_train_complete=1, min_holdout_complete=1, max_censor_rate=.2,
                min_retention_fraction=.3, min_mean_improvement_points=.1,
                min_total_improvement_points=0, correlation_bucket_seconds=10)


def settings():
    return dict(start=7200, end=7290, train_seconds=40, test_seconds=25,
                horizon=6, max_gap=2, cost_points=.5, min_evidence_folds=2)


def record(j, t, model, win=True, **kwargs):
    seq, _ = signal(j, t, model=model, **kwargs)
    book(j, t+1, 99, 100)
    book(j, t+2, 110, 111) if win else book(j, t+2, 96, 97)
    return seq


def fixture(db):
    with Journal(db) as j:
        record(j,7201,TREND,False)
        record(j,7212,SWEEP)
        record(j,7223,SWEEP)
        record(j,7241,TREND)
        first_hold=record(j,7252,SWEEP,False)
        record(j,7266,TREND,False)
        record(j,7277,SWEEP)
        tail=record(j,7287,BREAK)
    return first_hold, tail


def candidate(seq,t,model,side="BUY",regime="bullish_trend"):
    return dict(seq=seq,observed_ts=t,label_available_ts=t+10,
                candidate=dict(model=model,side=side),
                quality=dict(status="scored",inputs=dict(regime=regime)) if regime else dict(status="unavailable"))


class AllocationTests(unittest.TestCase):
    def test_shared_exposure_blocks_both_directions_even_censored(self):
        cs=[candidate(1,1,TREND),candidate(2,2,SWEEP),candidate(3,3,SWEEP,"SELL"),
            candidate(4,4,TREND),candidate(5,11,SWEEP),candidate(6,12,TREND,regime=None),
            candidate(7,25,TREND),candidate(8,29,BREAK)]
        calls=[]
        def label(c):
            calls.append(c["seq"])
            return dict(status="censored",net_points=None)
        rows=assess(cs,{TREND:["bullish_trend"],SWEEP:None},40,label)
        self.assertEqual([r["state"] for r in rows],
            ["censored","blocked_cross_model","blocked_opposite","blocked_same_model","censored",
             "unknown_regime","censored","excluded_model"])
        self.assertEqual(calls,[1,5,7])
        self.assertEqual(assess(cs[-2:],None,35,label)[0]["state"],"purged_boundary")

    def test_rolling_selection_and_actual_pooled_attribution(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"x.sqlite";_,tail=fixture(db);before=db.read_bytes()
            r=run(db,"X",settings(),plan())
            self.assertEqual(db.read_bytes(),before)
            e=r["evaluation"];a,b=e["folds"]
            self.assertEqual(a["selected"],"sweep_only")
            self.assertEqual(a["holdout_baseline"]["complete"],2)
            self.assertEqual(a["holdout_selected"]["complete"],1)
            self.assertTrue(a["holdout_comparison"]["deterioration_warning"])
            self.assertEqual(b["selected"],"regime_trend")
            self.assertNotIn(tail,{x["seq"] for x in r["labels"]})
            m=e["summary"]
            self.assertEqual(m["pooled_holdout"]["baseline"]["complete"],4)
            self.assertEqual(m["pooled_holdout"]["selected"]["complete"],2)
            self.assertEqual(sum(x["selected"]["complete"] for x in m["holdout_groups"]["model"].values()),2)
            self.assertFalse(r["execution_enabled"]);self.assertIsNone(r["live_probability"])

    def test_holdout_cannot_select_same_fold(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"x.sqlite";first,_=fixture(db)
            r=run(db,"X",settings(),plan())
            lookup={l["seq"]:dict(l) for l in r["labels"]}
            lookup[first]["net_points"]=100
            e=evaluate(r["candidates"],settings(),plan(),lambda c:lookup[c["seq"]])
            self.assertEqual(e["folds"][0]["selected"],r["evaluation"]["folds"][0]["selected"])
            self.assertEqual(e["folds"][0]["development"],r["evaluation"]["folds"][0]["development"])
            self.assertNotEqual(e["folds"][0]["holdout_selected"],r["evaluation"]["folds"][0]["holdout_selected"])

    def test_correlation_requires_paired_nonconstant_complete_buckets(self):
        def row(t,n,state="target"):
            return dict(observed_ts=t,state=state,label=dict(net_points=n))
        x=[row(1,1),row(11,2),row(21,3),row(31,4),row(32,None,"censored"),row(41,5)]
        y=[row(1,3),row(11,2),row(21,1),row(31,0)]
        c=correlation({TREND:x,SWEEP:y},0,45,plan())[0]
        self.assertEqual(c["paired_buckets"],3)
        self.assertAlmostEqual(c["pearson"],-1)
        self.assertIsNone(correlation({TREND:x,SWEEP:[row(1,2),row(11,2),row(21,2)]},0,45,plan())[0]["pearson"])
        self.assertIsNone(correlation({TREND:x,SWEEP:y[:2]},0,45,plan())[0]["pearson"])

    def test_plan_and_window_reject_unsafe_inputs(self):
        for rules in ({"baseline":{TREND:None}},{"bad":{TREND:["unknown"]}},{"bad":{TREND:[]}},{ "a":{TREND:None},"b":{TREND:None}}):
            with self.subTest(rules=rules),self.assertRaises(ValueError):
                validate_plan(dict(plan(),allocations=rules))
        for changes in (dict(test_seconds=10),dict(end=7250),dict(min_evidence_folds=3)):
            with self.assertRaises(ValueError):fold_plan(dict(settings(),**changes),plan())

    def test_report_http_and_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);db=root/"x.sqlite";report=root/"strategy-allocation.json";fixture(db)
            r=run(db,"X",settings(),plan());report.write_text(json.dumps(r))
            self.assertEqual(read_report(report,"X")["status"],"ready")
            self.assertEqual(read_report(report,"Y")["status"],"unavailable")
            server=ThreadingHTTPServer(("127.0.0.1",0),handler(db,"X",production_dir=root))
            th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
            try:
                url=f"http://127.0.0.1:{server.server_port}"
                with urlopen(url+"/strategy-allocation?file=ignored") as f:self.assertEqual(json.load(f)["status"],"ready")
                with urlopen(url) as f:self.assertIn(b'id="allocationFolds"',f.read())
            finally:
                server.shutdown();server.server_close();th.join()
            r["evaluation"]["folds"][0]["selected"]="trend_only";report.write_text(json.dumps(r))
            self.assertEqual(read_report(report,"X")["status"],"unavailable")

    def test_empty_recording(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"x.sqlite"
            with Journal(db):pass
            r=run(db,"X",settings(),plan())["evaluation"]
            self.assertFalse(r["summary"]["minimum_allocation_evidence_folds_met"])
            self.assertEqual(r["summary"]["selection_counts"]["baseline"],2)
            self.assertIsNone(r["summary"]["pooled_holdout"]["selected"]["total_net_points"])


if __name__=="__main__":unittest.main()
