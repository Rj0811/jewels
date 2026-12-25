import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

from api import handler
from journal import Journal
from parameter_sensitivity import prepare_policies, parse_plan
from regime_optimization import evaluate, groups, route, run, read_report, summarize
from test_parameter_sensitivity import plan, fixture
from test_walk_forward import candidate, quote


def tagged(t,r="bullish_trend",v="normal",**kw):
    c=candidate(t,**kw)
    c["regime_context"]=dict(regime=r,volatility=v,as_of_ts=t,bar_close_ts=t//60*60)
    return c


def sample():
    s=fixture()
    for key,items in s["parameters"].items():
        s["parameters"][key]=[tagged(c["observed_ts"]) for c in items]
    return s


class RegimeOptimizationTests(unittest.TestCase):
    def test_development_only_and_fallback(self):
        s=sample()
        first=evaluate([s],plan(),100,220,"direction")[0]
        m=first["selection_map"]
        self.assertEqual(m["bullish_trend"]["selected"],"lower_delta")
        self.assertEqual(m["balanced"]["selected"],"baseline")
        self.assertEqual(m["balanced"]["reason"],"no_development_candidates")
        self.assertEqual(m["unknown"]["reason"],"unknown_regime")
        self.assertTrue(first["deterioration_warning"])
        self.assertLess(first["holdout_delta"]["mean_net_points"],0)
        s["quotes"]=[quote(q["ts"],110,111) if q["ts"]==157 else q for q in s["quotes"]]
        second=evaluate([s],plan(),100,220,"direction")[0]
        self.assertEqual(first["selection_map"],second["selection_map"])
        self.assertNotEqual(first["holdout_delta"],second["holdout_delta"])

    def test_dimensions_and_unknown(self):
        s=sample()
        s["parameters"]["more_depth"][0]=candidate(125)
        for dim,key in [("direction","bullish_trend"),("volatility","normal"),("combined","bullish_trend/normal")]:
            a=evaluate([s],plan(),100,220,dim)[0]
            self.assertEqual(set(a["selection_map"]),set(groups(dim)))
            self.assertEqual(a["selection_map"][key]["selected"],"baseline")
            self.assertEqual(a["selection_map"][key]["reason"],"incomplete_development_comparison")
        with self.assertRaises(ValueError):groups("auto")

    def test_routing_dedup_and_global_overlap(self):
        s=sample()
        # Variant is chosen for bullish trend; baseline supplies unknown/balanced.
        # Both groups' holdout events at 155 and 156 enter the combined stream.
        # The second is embargoed, and a later duplicate of the first is removed.
        s["parameters"]["baseline"]=[tagged(110),tagged(156,"balanced",model="other"),
                                     tagged(159,"balanced",trigger=155),candidate(168),tagged(185)]
        s["quotes"].extend([quote(169),quote(170,110,111)])
        s["quotes"].sort(key=lambda q:q["ts"])
        s["parameters"]["lower_delta"][1]=tagged(155)
        a=evaluate([s],plan(),100,220,"direction")[0]
        self.assertEqual(a["selection_map"]["bullish_trend"]["selected"],"lower_delta")
        prepared=prepare_policies([s],parse_plan(plan()))
        stream=route(prepared,a["selection_map"],140,180,"direction")
        self.assertEqual(stream[0]["candidate_times"],[155,156,168])
        self.assertEqual(a["holdout_routed"]["candidate_count"],3)
        self.assertEqual(a["holdout_routed"]["skipped_overlap"],1)
        self.assertEqual(a["holdout_routed"]["metrics"]["complete"],2)

    def test_reset_censors_routed_candidate(self):
        s=sample()
        parts=[]
        for lo,hi in [(100,156),(156,220)]:
            parts.append(dict(first_observed=lo,last_observed=hi,
                parameters={k:[c for c in v if lo<c["observed_ts"]<=hi] for k,v in s["parameters"].items()},
                quotes=[q for q in s["quotes"] if lo<q["ts"]<=hi]))
        a=evaluate(parts,plan(),100,220,"direction")[0]
        self.assertEqual(a["selection_map"]["bullish_trend"]["selected"],"lower_delta")
        self.assertEqual(a["holdout_routed"]["metrics"]["censored"],1)
        self.assertIsNone(a["holdout_delta"])

    def test_future_regime_context_rejected(self):
        s=sample();s["parameters"]["baseline"][0]["regime_context"]["bar_close_ts"]=120
        with self.assertRaises(ValueError):evaluate([s],plan(),100,220,"combined")

    def test_real_replay_and_saved_dashboard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);db=root/"recording.sqlite";path=root/"regime-optimization.json"
            with Journal(db) as j:
                for t in range(100,221):
                    if t==100:j.append("X","feed_reset",t,{"reason":"session_start"},observed_ts=t)
                    j.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)
                    j.append("X","book",t,dict(buy=[dict(price=99,size=1)],sell=[dict(price=100,size=1)]),observed_ts=t)
            before=db.read_bytes()
            r=run(db,"X",1,plan(),start=100,end=220,dimension="direction")
            self.assertEqual(r["status"],"evaluated")
            self.assertEqual(r["summary"]["variant_mapping_folds"],0)
            self.assertFalse(r["execution_enabled"])
            self.assertEqual(db.read_bytes(),before)
            folds=evaluate([sample()],plan(),100,220,"direction")
            r.update(folds=folds,summary=summarize(folds))
            path.write_text(json.dumps(r))
            self.assertEqual(read_report(path,"X")["status"],"ready")
            self.assertEqual(read_report(path,"Y")["status"],"unavailable")
            server=ThreadingHTTPServer(("127.0.0.1",0),handler(db,"X",production_dir=root))
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                url=f"http://127.0.0.1:{server.server_port}"
                with urlopen(url+"/regime-optimization?file=ignored",timeout=5) as response:
                    self.assertEqual(json.load(response)["status"],"ready")
                with urlopen(url,timeout=5) as response:
                    self.assertIn(b'id="regimeOptGroups"',response.read())
            finally:
                server.shutdown();server.server_close();thread.join()
            r["folds"][0]["selection_map"]["unknown"]["selected"]="lower_delta"
            path.write_text(json.dumps(r))
            self.assertEqual(read_report(path,"X")["status"],"unavailable")
            with Journal(db) as j:
                j.append("X","book",221,dict(buy=[dict(price=100,size=1)],sell=[dict(price=99,size=1)]),observed_ts=221)
            blocked=run(db,"X",1,plan(),start=100,end=220,dimension="direction")
            self.assertEqual(blocked["status"],"audit_blocked")
            self.assertEqual(blocked["folds"],[])


if __name__=="__main__":
    unittest.main()
