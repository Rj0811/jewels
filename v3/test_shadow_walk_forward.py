import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

from api import handler
from journal import Journal
from shadow_filter import assess
from shadow_walk_forward import fold_plan,run,evaluate,read_report
from test_shadow_filter import plan,signal
from test_signal_quality import book


def settings():
    return dict(start=7200,end=7285,train_seconds=40,test_seconds=20,horizon=6,max_gap=2,cost_points=.5,min_evidence_folds=2)


def fixture(db):
    with Journal(db) as j:
        signal(j,7202,high=False,win=False)
        signal(j,7205)
        signal(j,7220)
        low=signal(j,7242,high=False)
        high=signal(j,7245,win=False)
        boundary=signal(j,7255)
        signal(j,7262,high=False,win=False)
        admission=signal(j,7265)
        signal(j,7275)
        tail=signal(j,7282)
    return dict(low=low,high=high,boundary=boundary,admission=admission,tail=tail)


class ShadowWalkForwardTests(unittest.TestCase):
    def test_fold_bounds_and_minimums(self):
        s=settings();f=fold_plan(s,plan())
        self.assertEqual([(x["development_start"],x["holdout_start"],x["holdout_end"]) for x in f],[(7200,7240,7260),(7220,7260,7280)])
        for k,v in (("train_seconds",10),("test_seconds",10),("end",7259),("end",7800),("min_evidence_folds",3),
                    ("min_evidence_folds",1),("test_seconds",20.5)):
            with self.subTest(k=k),self.assertRaises(ValueError):fold_plan(dict(s,**{k:v}),plan())

    def test_frozen_selection_pool_and_attribution(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"recording.sqlite";ids=fixture(db);before=db.read_bytes()
            with patch("shadow_filter.assess",wraps=assess) as spy:
                r=run(db,"X",settings(),plan())
            self.assertEqual(db.read_bytes(),before)
            e=r["evaluation"];a,b=e["folds"];m=e["summary"]
            self.assertEqual([f["selection"]["selected"] for f in e["folds"]],["score_80","baseline"])
            self.assertEqual([c.args[1] for c in spy.call_args_list],[None,60,80,95,None,80,None,60,80,95,None])
            self.assertEqual(a["holdout_baseline"]["total_net_points"],9.5)
            self.assertEqual(a["holdout_selected"]["total_net_points"],-4.5)
            self.assertEqual(b["holdout_selected"]["total_net_points"],-4.5)
            self.assertEqual(m["pooled_holdout"]["baseline"]["total_net_points"],5)
            self.assertEqual(m["pooled_holdout"]["selected"]["total_net_points"],-9)
            self.assertEqual(m["pooled_holdout"]["total_net_delta_points"],-14)
            self.assertEqual(m["pooled_holdout"]["baseline"]["candidates"],6)
            self.assertEqual(m["pooled_holdout"]["baseline"]["complete"],2)
            self.assertEqual(m["holdout_groups"]["regime"]["bullish_trend"],m["pooled_holdout"])
            self.assertEqual(m["holdout_groups"]["model"]["trend_pullback_candidate"],m["pooled_holdout"])
            self.assertEqual(m["threshold_deterioration_folds"],1)
            self.assertEqual(m["threshold_improvement_folds"],0)
            self.assertEqual(m["baseline_fallback_folds"],1)
            self.assertEqual(m["adjacent_selection_changes"],1)
            self.assertEqual(m["unused_tail_candidates"],1)
            self.assertEqual(m["unused_tail_seconds"],5)
            self.assertTrue(m["all_folds_evidence_met"])
            self.assertFalse(m["minimum_threshold_evidence_folds_met"])
            self.assertEqual(m["mean_fold_delta_points"],-7)
            keys={x["seq"] for x in r["labels"]}
            self.assertNotIn(ids["tail"],keys)
            self.assertNotIn(ids["boundary"],keys)
            self.assertNotIn(ids["admission"],keys) # second fold selected baseline only
            self.assertFalse(r["execution_enabled"]);self.assertIsNone(r["live_probability"])

    def test_future_labels_never_select_same_fold(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"recording.sqlite";ids=fixture(db)
            first=run(db,"X",settings(),plan())
            labels={l["seq"]:dict(l) for l in first["labels"]}
            labels[ids["low"]]["net_points"]=-100;labels[ids["high"]]["net_points"]=100
            requests=[]
            def lookup(c):
                requests.append(c["observed_ts"])
                return labels.get(c["seq"],dict(seq=c["seq"],status="target",net_points=9.5,exit_ts=c["observed_ts"]+2))
            second=evaluate(first["candidates"],settings(),plan(),lookup)
            self.assertEqual(second["folds"][0]["selection"],first["evaluation"]["folds"][0]["selection"])
            self.assertEqual(second["folds"][1]["selection"]["selected"],"score_80")
            self.assertNotEqual(second["folds"][1]["selection"],first["evaluation"]["folds"][1]["selection"])
            self.assertEqual(second["summary"]["adjacent_selection_changes"],0)
            self.assertEqual(second["summary"]["same_selection_fraction"],1)
            self.assertTrue(all(t<7240 for t in requests[:4]))
            self.assertNotIn(7282,requests)

    def test_missing_scores_reset_and_insufficient_fold(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"recording.sqlite"
            with Journal(db) as j:
                signal(j,7202,scored=False,win=False);signal(j,7220)
                signal(j,7242,quotes=False);book(j,7243,99,100)
                j.append("X","feed_reset",7244,{"reason":"feed_interrupted"},observed_ts=7244)
                book(j,7245,110,111)
                signal(j,7262,scored=False)
            r=run(db,"X",settings(),plan())["evaluation"]
            self.assertEqual(r["folds"][0]["selection"]["reason"],"insufficient_score_coverage")
            self.assertEqual(r["folds"][0]["holdout_baseline"]["censored"],1)
            self.assertFalse(r["summary"]["all_folds_evidence_met"])
            self.assertIsNone(r["summary"]["mean_fold_delta_points"])
            self.assertEqual(r["summary"]["holdout_groups"]["regime"]["unknown"]["baseline"]["complete"],1)
            self.assertEqual(r["summary"]["pooled_holdout"]["baseline"]["censored"],1)

    def test_report_http_and_selection_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);db=root/"recording.sqlite";report=root/"shadow-walk-forward.json";ids=fixture(db)
            r=run(db,"X",settings(),plan());report.write_text(json.dumps(r))
            self.assertEqual(read_report(report,"X")["status"],"ready")
            self.assertEqual(read_report(report,"Y")["status"],"unavailable")
            server=ThreadingHTTPServer(("127.0.0.1",0),handler(db,"X",production_dir=root))
            th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
            try:
                url=f"http://127.0.0.1:{server.server_port}"
                with urlopen(url+"/shadow-walk-forward?file=ignored") as response:self.assertEqual(json.load(response)["status"],"ready")
                with urlopen(url) as response:self.assertIn(b'id="shadowWalkFolds"',response.read())
            finally:server.shutdown();server.server_close();th.join()
            r["evaluation"]["folds"][0]["selection"]["selected"]="score_60";report.write_text(json.dumps(r))
            self.assertEqual(read_report(report,"X")["status"],"unavailable")
            r=run(db,"X",settings(),plan());r["labels"].append(dict(seq=ids["tail"],status="censored",net_points=None,exit_ts=None))
            report.write_text(json.dumps(r));self.assertEqual(read_report(report,"X")["status"],"unavailable")

    def test_empty_recording_has_no_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"recording.sqlite"
            with Journal(db):pass
            r=run(db,"X",settings(),plan())["evaluation"]
            self.assertEqual(r["summary"]["baseline_fallback_folds"],2)
            self.assertFalse(r["summary"]["minimum_evidence_folds_met"])
            self.assertIsNone(r["summary"]["pooled_holdout"]["mean_net_delta_points"])


if __name__=="__main__":unittest.main()
