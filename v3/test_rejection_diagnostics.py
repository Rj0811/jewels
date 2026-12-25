import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ablation import run
from dashboard_data import read_reports
from journal import Journal
from research_policies import ABLATIONS, POLICIES
from test_walk_forward import candidate
from test_ablation import settings


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/"recording.sqlite"

    def write(self,reset=None,invalid=False):
        with Journal(self.path) as j:
            for t in range(100,221):
                if t in (100,reset):
                    j.append("X","feed_reset",t,{"reason":"session_start" if t==100 else "feed_interrupted"},observed_ts=t)
                bid=110 if t==143 else 94 if t==182 else 99
                j.append("X","book",t,dict(buy=[dict(price=bid,size=1)],
                           sell=[dict(price=bid if invalid and t==110 else bid+1,size=1)]),observed_ts=t)
                if t in (100,reset):
                    j.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)

    def study(self,table,**overrides):
        class FakePipeline:
            def __init__(self,*args,**kwargs): self.t=0
            def ingest(self,e): self.t=e["observed_ts"]
            def research_snapshot(self):
                full,alts,reason=table.get(self.t,(None,{},"incomplete evidence"))
                return dict(candidate=full,comparison_candidates={k:alts.get(k) for k in POLICIES if k!="full"},
                            reasons=[reason])
        with patch("research_replay.Pipeline",FakePipeline):
            return run(self.path,"X",1,cadence=1,**dict(settings(),**overrides))

    def test_causal_first_opportunity_vs_repeated_snapshots_and_full_prior(self):
        self.write()
        name="no_orderflow_confirmation"
        def c(t,trigger=None): return candidate(t,trigger=trigger)
        r=self.study({
            130:(c(130),{},"candidate"), # development full signal
            140:(None,{name:c(140,130)},"order flow or depth disagreement"), # already accepted
            141:(None,{name:c(141)},"order flow or depth disagreement"),
            144:(None,{name:c(144,141)},"order flow or depth disagreement"), # repeated
            145:(c(145,141),{},"candidate"), # later full acceptance does not erase earlier
            146:(None,{name:c(146)},"no stacked imbalance"), # overlaps
            170:(None,{name:c(170)},"no stacked imbalance"), # purged
            180:(None,{name:c(180)},"order flow or depth disagreement"),
            190:(c(190),{name:c(190)},"candidate"), # full available
            195:(None,{"regime_trend_baseline":c(195)},"ineligible regime"), # baseline not omission
        })
        d=r["evaluation"]["rejection_diagnostics"]
        p=d["policies"][name]
        self.assertEqual(d["snapshots"],80)
        self.assertEqual(d["full_candidate_snapshots"],2)
        self.assertEqual(d["rejected_snapshots"],78)
        self.assertEqual(p["recovered_snapshots"],6)
        self.assertEqual(p["candidate_count"],4)
        self.assertEqual(p["skipped_overlap"],1)
        self.assertEqual(p["purged_boundary"],1)
        self.assertEqual(p["overall"]["targets"],1)
        self.assertEqual(p["overall"]["stops"],1)
        self.assertEqual(p["opportunity_reasons"],{"order flow or depth disagreement":2,"no stacked imbalance":2})
        self.assertEqual(set(d["policies"]),set(ABLATIONS))
        self.assertFalse(d["execution_enabled"])
        self.assertIsNone(d["live_probability"])

    def test_feed_reset_never_borrows_later_quote(self):
        self.write(reset=142)
        r=self.study({140:(None,{"no_liquidity_confirmation":candidate(140)},"order flow or depth disagreement")})
        p=r["evaluation"]["rejection_diagnostics"]["policies"]["no_liquidity_confirmation"]["overall"]
        self.assertEqual(p["censored"],1)
        self.assertEqual(p["complete"],0)
        self.assertIsNone(p["mean_net_points"])

    def test_holdout_only_and_same_snapshot_multi_policy_not_pooled(self):
        self.write()
        a,b=list(ABLATIONS)[:2]
        r=self.study({110:(None,{a:candidate(110)},"development only"),
                      141:(None,{a:candidate(141),b:candidate(141)},"both counterfactuals")})
        d=r["evaluation"]["rejection_diagnostics"]
        self.assertNotIn("development only",d["first_rejection_reasons"])
        self.assertEqual(d["recovered_snapshot_count"],1)
        self.assertEqual(d["recovered_by_any_omission"],{"both counterfactuals":1})
        self.assertEqual(d["policies"][a]["candidate_count"],1)
        self.assertEqual(d["policies"][b]["candidate_count"],1)
        self.assertTrue(d["cross_policy_results_not_pooled"])

    def test_warmup_and_audit_never_create_missed_candidates(self):
        self.write()
        r=run(self.path,"X",1,cadence=1,**settings())
        d=r["evaluation"]["rejection_diagnostics"]
        self.assertEqual(d["comparison_reached_snapshots"],0)
        self.assertEqual(d["recovered_snapshot_count"],0)
        self.assertEqual(d["rejected_snapshots"],80)
        self.assertTrue(all(p["overall"]["complete"]==0 for p in d["policies"].values()))
        other=self.root/"bad.sqlite"
        self.path=other
        self.write(invalid=True)
        r=run(other,"X",1,cadence=1,**settings())
        self.assertFalse(r["eligible"])
        self.assertNotIn("evaluation",r)

    def test_dashboard_projection_backward_compatible_and_invalid_isolated(self):
        self.write()
        before=self.path.read_bytes()
        r=self.study({141:(None,{"no_orderflow_confirmation":candidate(141)},"flow")},selection_stop=4)
        path=self.root/"ablation.json"
        def view():
            path.write_text(json.dumps(r))
            return read_reports({"ablation":path},"X")["reports"]["ablation"]
        p=view()
        self.assertEqual(p["status"],"ready")
        self.assertEqual(p["rejection_diagnostics"]["status"],"ready")
        self.assertEqual(p["rejection_diagnostics"]["selection_settings"]["stop"],4)
        self.assertEqual(p["rejection_diagnostics"]["policies"]["no_orderflow_confirmation"]["overall"]["targets"],1)
        d=r["evaluation"]["rejection_diagnostics"]
        d["rejected_snapshots"]+=1
        self.assertEqual(view()["rejection_diagnostics"]["status"],"unavailable")
        del r["evaluation"]["rejection_diagnostics"]
        self.assertNotIn("rejection_diagnostics",view())
        self.assertEqual(before,self.path.read_bytes())

    def test_explicit_selection_settings_propagate_without_runtime_change(self):
        self.write()
        calls=[]
        class Fake:
            def __init__(self,*args,**kwargs): calls.append(kwargs)
            def ingest(self,e): pass
            def research_snapshot(self): return {"candidate":None}
        with patch("research_replay.Pipeline",Fake):
            r=run(self.path,"X",1,cadence=1,selection_target=11,selection_stop=4,selection_cost_points=.2,
                  selection_max_spread=.5,**settings())
        self.assertEqual(calls,[dict(target=11,stop=4,cost_points=.2,max_spread=.5)])
        self.assertEqual(r["evaluation"]["rejection_diagnostics"]["selection_settings"],calls[0])
        with self.assertRaises(ValueError):
            run(self.path,"X",1,selection_stop=0,**settings())

if __name__=="__main__":
    unittest.main()
