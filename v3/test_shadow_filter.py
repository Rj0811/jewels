import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen
from unittest.mock import patch

from api import handler
from assistant import explain
from journal import Journal
from shadow_filter import run, read_report, assess, evaluate, validate_plan, choose
from test_signal_quality import snapshot, book


def plan():
    return dict(thresholds=[60,80,95],min_train_complete=1,min_holdout_complete=1,
                max_censor_rate=.2,min_scored_fraction=.9,min_retention_fraction=.3,
                min_mean_improvement_points=.1,min_total_improvement_points=0)


def settings():
    return dict(start=7200,cutoff=7240,end=7280,horizon=6,max_gap=2,cost_points=.5)


def signal(j,t,*,high=True,win=True,scored=True,quotes=True):
    s=snapshot(t)
    if not high:
        s["evidence"]["current"]["delta_fraction"]=0
        s["liquidity"]["imbalance"]=0
    c=s["candidate"]
    seq=j.append("X","candidate",c["trigger_ts"],c,observed_ts=t)
    if scored:j.append("X","intelligence",t,explain(s),observed_ts=t)
    if quotes:
        book(j,t+1,99,100)
        book(j,t+2,110,111) if win else book(j,t+2,96,97)
    return seq


def fixture(db):
    with Journal(db) as j:
        low=signal(j,7202,high=False,win=False)
        newly_dev=signal(j,7205)
        high=signal(j,7220)
        signal(j,7235,quotes=False)
        missed=signal(j,7242,high=False)
        newly_hold=signal(j,7245,win=False)
        common=signal(j,7255)
        avoided=signal(j,7267,high=False,win=False)
        signal(j,7278,quotes=False)
    return dict(low=low,newly_dev=newly_dev,high=high,missed=missed,newly_hold=newly_hold,common=common,avoided=avoided)


class ShadowFilterTests(unittest.TestCase):
    def test_selection_and_separate_holdout_embargo(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"recording.sqlite";ids=fixture(db);before=db.read_bytes()
            with patch("shadow_filter.assess",wraps=assess) as spy:
                r=run(db,"X",settings(),plan())
            self.assertEqual(db.read_bytes(),before)
            e=r["evaluation"]
            self.assertEqual(e["selection"]["selected"],"score_80")
            self.assertEqual(e["selection"]["diagnostics"]["score_95"]["reason"],"insufficient_threshold_evidence")
            self.assertEqual([c.args[1] for c in spy.call_args_list],[None,60,80,95,None,80])
            self.assertEqual([c.args[2] for c in spy.call_args_list],[7240]*4+[7280]*2)
            self.assertEqual(e["development"]["baseline"]["total_net_points"],5)
            self.assertEqual(e["development"]["score_80"]["total_net_points"],19)
            self.assertEqual(e["holdout_baseline"]["total_net_points"],14.5)
            self.assertEqual(e["holdout_selected"]["total_net_points"],5)
            h=e["holdout_comparison"]
            self.assertTrue(h["deterioration_warning"])
            self.assertEqual(h["common_attempts"],1)
            self.assertEqual(h["baseline_only_filter_rejections"]["positive"],1)
            self.assertEqual(h["baseline_only_filter_rejections"]["negative"],1)
            self.assertEqual(h["newly_admitted"]["negative"],1)
            self.assertIn(ids["newly_dev"],{x["seq"] for x in r["labels"]})
            self.assertFalse(r["execution_enabled"])
            self.assertIsNone(r["live_probability"])

    def test_holdout_changes_never_change_frozen_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"recording.sqlite";fixture(db)
            first=run(db,"X",settings(),plan())
            labels={r["seq"]:dict(r) for r in first["labels"]}
            for c in first["candidates"]:
                if c["observed_ts"]>=7240 and c["seq"] in labels:
                    labels[c["seq"]]["net_points"]=100
            second=evaluate(first["candidates"],settings(),plan(),lambda c:labels[c["seq"]])
            self.assertEqual(second["selection"],first["evaluation"]["selection"])
            self.assertNotEqual(second["holdout_selected"],first["evaluation"]["holdout_selected"])

    def test_legacy_coverage_fallback_and_unknown_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"recording.sqlite"
            with Journal(db) as j:
                signal(j,7202,high=False,win=False,scored=False)
                signal(j,7215)
                signal(j,7242,scored=False)
                signal(j,7255)
            r=run(db,"X",settings(),plan())["evaluation"]
            self.assertEqual(r["selection"]["reason"],"insufficient_score_coverage")
            self.assertEqual(r["holdout_baseline"],r["holdout_selected"])
            self.assertEqual(r["development"]["score_80"]["rejected_unscored"],1)
            p=plan();p["min_scored_fraction"]=.5
            r=run(db,"X",settings(),p)["evaluation"]
            self.assertEqual(r["selection"]["selected"],"score_60")
            self.assertEqual(r["holdout_selected"]["rejected_unscored"],1)
            self.assertTrue(r["holdout_comparison"]["deterioration_warning"])

    def test_reset_censor_and_boundary_no_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"recording.sqlite"
            with Journal(db) as j:
                signal(j,7202,high=False,win=False);signal(j,7215)
                seq=signal(j,7242,quotes=False);book(j,7243,99,100)
                j.append("X","feed_reset",7244,{"reason":"feed_interrupted"},observed_ts=7244)
                book(j,7245,110,111)
                boundary=signal(j,7278,quotes=False)
            r=run(db,"X",settings(),plan())
            self.assertEqual(r["evaluation"]["selection"]["selected"],"score_80")
            self.assertEqual(r["evaluation"]["holdout_selected"]["censored"],1)
            self.assertTrue(r["evaluation"]["holdout_comparison"]["deterioration_warning"])
            self.assertIsNone(r["evaluation"]["holdout_comparison"]["delta"])
            labels={l["seq"]:l for l in r["labels"]}
            self.assertEqual(labels[seq]["status"],"censored")
            self.assertNotIn(boundary,labels)

    def test_selection_gates_and_ties(self):
        p=plan()
        for k,v in [("thresholds",[80,60]),("thresholds",[60,60]),("thresholds",[0]),("min_scored_fraction",0),
                    ("min_retention_fraction",0),("max_censor_rate",1),("min_total_improvement_points",-1)]:
            q=dict(p,**{k:v})
            with self.subTest(k=k),self.assertRaises(ValueError):validate_plan(q)
        base=dict(evidence_minimum_met=True,score_coverage=1,attempted=10,mean_net_points=1,total_net_points=10)
        better=dict(base,attempted=5,mean_net_points=3,total_net_points=15)
        dev={"baseline":base,"score_60":better,"score_80":better,"score_95":dict(better,attempted=1)}
        self.assertEqual(choose(dev,p)["selected"],"score_60")
        self.assertEqual(choose(dev,p)["diagnostics"]["score_95"]["reason"],"retention_below_minimum")
        dev["score_60"]=dict(better,total_net_points=9)
        self.assertEqual(choose(dev,p)["diagnostics"]["score_60"]["reason"],"total_improvement_below_minimum")
        dev["baseline"]=dict(base,evidence_minimum_met=False)
        self.assertEqual(choose(dev,p)["selected"],"baseline")

    def test_read_report_http_and_tampered_selection_or_extra_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);db=root/"recording.sqlite";path=root/"shadow-filter.json";fixture(db)
            r=run(db,"X",settings(),plan());path.write_text(json.dumps(r))
            self.assertEqual(read_report(path,"X")["status"],"ready")
            self.assertEqual(read_report(path,"Y")["status"],"unavailable")
            server=ThreadingHTTPServer(("127.0.0.1",0),handler(db,"X",production_dir=root))
            th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
            try:
                url=f"http://127.0.0.1:{server.server_port}"
                with urlopen(url+"/shadow-filter?file=ignored") as response:self.assertEqual(json.load(response)["status"],"ready")
                with urlopen(url) as response:self.assertIn(b'id="shadowFilterHoldout"',response.read())
            finally:server.shutdown();server.server_close();th.join()
            r["evaluation"]["selection"]["selected"]="score_60";path.write_text(json.dumps(r))
            self.assertEqual(read_report(path,"X")["status"],"unavailable")
            r=run(db,"X",settings(),plan())
            c=r["candidates"][-1];r["labels"].append(dict(seq=c["seq"],status="censored",net_points=None,exit_ts=None))
            path.write_text(json.dumps(r));self.assertEqual(read_report(path,"X")["status"],"unavailable")

    def test_no_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"recording.sqlite"
            with Journal(db):pass
            r=run(db,"X",settings(),plan())
            self.assertEqual(r["evaluation"]["selection"]["reason"],"baseline_evidence_unavailable")
            self.assertFalse(r["evaluation"]["holdout_comparison"]["evidence_minimum_met"])
            self.assertIsNone(r["evaluation"]["holdout_comparison"]["delta"])


if __name__=="__main__":unittest.main()
