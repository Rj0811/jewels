import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from research_policies import compare,POLICIES,ABLATIONS,BASELINES
from strategy import evaluate
from pipeline import Pipeline
from ablation import compare_segments,run
from journal import Journal
from test_walk_forward import candidate,quote,fixture


def evidence_args(**overrides):
    args=dict(now=120,quote=dict(bid=99.5,ask=100,ts=120),
        regime=dict(regime="bullish_trend",volatility="normal"),
        structure=dict(ready=True,bias="bullish",events=[dict(kind="BOS",direction="bullish",ts=119)]),
        flow=dict(delta_fraction=.5,buy_stacks=[1],sell_stacks=[]),
        evidence=dict(ready=True),auction=dict(val=98,vah=102),
        liquidity=dict(fresh=True,imbalance=.2),alignment="bullish")
    args.update(overrides)
    return args


def alternatives(**overrides):
    return compare(higher_structure={"ready":True,"bias":"bullish"},regime_bar_ts=60,
                   **evidence_args(**overrides))


class ResearchPolicyTests(unittest.TestCase):
    def test_full_policy_unchanged_and_variants_never_executable(self):
        args=evidence_args()
        full=evaluate(**args)
        variant=alternatives()
        self.assertIsNotNone(full["candidate"])
        self.assertEqual(set(variant),set(POLICIES)-{"full"})
        for name,c in variant.items():
            self.assertIsNotNone(c,name)
            self.assertFalse(c["executable"])
            self.assertEqual(c["observed_ts"],120)
            if name in ABLATIONS:
                self.assertEqual({k:v for k,v in c.items() if k!="observed_ts"},full["candidate"])
        self.assertIsNone(full["probability"])

    def test_directional_orderflow_only_removed(self):
        flow=dict(delta_fraction=-.3,buy_stacks=[],sell_stacks=[1])
        self.assertIsNone(evaluate(**evidence_args(flow=flow))["candidate"])
        out=alternatives(flow=flow)
        self.assertIsNotNone(out["no_orderflow_confirmation"])
        self.assertTrue(all(out[n] is None for n in ABLATIONS if n!="no_orderflow_confirmation"))

    def test_liquidity_only_removed(self):
        liquidity=dict(fresh=True,imbalance=-.5)
        self.assertIsNone(evaluate(**evidence_args(liquidity=liquidity))["candidate"])
        out=alternatives(liquidity=liquidity)
        self.assertIsNotNone(out["no_liquidity_confirmation"])
        self.assertTrue(all(out[n] is None for n in ABLATIONS if n!="no_liquidity_confirmation"))

    def test_higher_alignment_only_removed(self):
        self.assertIsNone(evaluate(**evidence_args(alignment="mixed"))["candidate"])
        out=alternatives(alignment="mixed")
        self.assertIsNotNone(out["no_higher_alignment"])
        self.assertTrue(all(out[n] is None for n in ABLATIONS if n!="no_higher_alignment"))

    def test_auction_location_only_removed(self):
        a=dict(val=101,vah=103)
        self.assertIsNone(evaluate(**evidence_args(auction=a))["candidate"])
        out=alternatives(auction=a)
        self.assertIsNotNone(out["no_auction_location"])
        self.assertTrue(all(out[n] is None for n in ABLATIONS if n!="no_auction_location"))

    def test_invalid_or_stale_input_never_bypassed(self):
        for changes in (dict(quote=dict(bid=99.5,ask=100,ts=114)),
                        dict(flow=dict(delta_fraction=None,buy_stacks=[],sell_stacks=[])),
                        dict(liquidity=dict(fresh=False,imbalance=.2)),
                        dict(auction=dict(val=102,vah=98)),
                        dict(evidence=dict(ready=False)),dict(cost_points=.1)):
            with self.subTest(changes=changes):
                self.assertTrue(all(v is None for v in alternatives(**changes).values()))
        self.assertTrue(all(v is None for v in compare(
            higher_structure={"ready":False},regime_bar_ts=60,**evidence_args()).values()))

    def test_sweep_absorption_not_removed_by_flow_ablation(self):
        args=dict(regime=dict(regime="balanced",volatility="normal"),
                  structure=dict(ready=True,bias="bullish",
                     events=[dict(kind="sweep_candidate",side="low",ts=117),
                             dict(kind="BOS",direction="bullish",ts=119)]),
                  evidence=dict(ready=True,absorption_candidate=None),
                  auction=dict(val=101,vah=103))
        self.assertIsNone(alternatives(**args)["no_orderflow_confirmation"])
        args["evidence"]["absorption_candidate"]="buyer"
        self.assertIsNotNone(alternatives(**args)["no_orderflow_confirmation"])

    def test_regime_baseline_does_not_use_future_or_open_bar(self):
        out=compare(higher_structure={"ready":True},regime_bar_ts=61,**evidence_args())
        self.assertIsNone(out["regime_trend_baseline"])
        good=alternatives()["regime_trend_baseline"]
        self.assertEqual(good["trigger_ts"],120)
        self.assertEqual(good["side"],"BUY")

    def test_no_comparison_before_warmup_and_no_runtime_variants(self):
        p=Pipeline("X",1)
        self.assertNotIn("comparison_candidates",p.snapshot())
        self.assertNotIn("comparison_candidates",p.research_snapshot())
        self.assertIsNone(p.research_snapshot()["candidate"])

    def test_shared_pipeline_snapshot_runs_alternatives_only_on_explicit_research_path(self):
        p=Pipeline("X",.5,profile_seconds=1)
        p.ingest(dict(seq=1,symbol="X",kind="trade",observed_ts=100,exchange_ts=100,
                      payload=dict(price=100,size=1,side="buy")))
        p.ingest(dict(seq=2,symbol="X",kind="book",observed_ts=120,exchange_ts=120,
                      payload=dict(buy=[dict(price=99.5,size=1)],sell=[dict(price=100,size=1)])))
        p.last_regime_bar=60
        args=evidence_args()
        with patch("pipeline.classify",return_value=args["regime"]), \
             patch("pipeline.structure",return_value=args["structure"]), \
             patch("pipeline.evidence",return_value=dict(args["evidence"],current=args["flow"])), \
             patch("pipeline.profile",return_value=args["auction"]), \
             patch.object(p.depth,"snapshot",return_value=args["liquidity"]), \
             patch("research_policies.compare",wraps=compare) as comparator:
            normal=p.snapshot()
            comparator.assert_not_called()
            study=p.research_snapshot()
            comparator.assert_called_once()
        self.assertEqual(normal["candidate"],study["candidate"])
        self.assertIsNotNone(normal["candidate"])
        self.assertNotIn("comparison_candidates",normal)
        self.assertTrue(all(c is not None for c in study["comparison_candidates"].values()))

    def test_public_strategy_does_not_accept_omission(self):
        with self.assertRaises(TypeError):
            evaluate(**evidence_args(),omit="no_orderflow_confirmation")


def settings():
    return dict(start=100,end=220,train_seconds=40,test_seconds=40,
                horizon=6,max_gap=2,cost_points=.5,min_samples=1)


class ComparisonTests(unittest.TestCase):
    def test_same_windows_and_distinct_policy_outcomes(self):
        s=fixture()
        full=[candidate(140),candidate(180)]
        policies={k:list(full) for k in POLICIES}
        policies["no_orderflow_confirmation"]=[candidate(140)]
        policies["regime_trend_baseline"]=[]
        s=dict(s,policies=policies)
        report=compare_segments([s],**settings())
        self.assertEqual(len(report["policies"]),7)
        self.assertEqual(report["evaluated_folds"],2)
        for v in report["policies"].values():
            self.assertEqual([(f["holdout_start"],f["holdout_end"]) for f in v["evaluation"]["folds"]],
                             [(140,180),(180,220)])
        alt=report["policies"]["no_orderflow_confirmation"]["versus_full"]
        self.assertEqual(alt["complete_count_difference"],-1)
        self.assertAlmostEqual(alt["mean_net_points_difference"],8)
        self.assertTrue(alt["both_sample_minimum_met"])
        overlap=report["policies"]["no_orderflow_confirmation"]["holdout_signal_overlap"]
        self.assertEqual((overlap["shared_observation_side_count"],overlap["full_only"],overlap["variant_only"]),(1,1,0))
        empty=report["policies"]["regime_trend_baseline"]["versus_full"]
        self.assertIsNone(empty["mean_net_points_difference"])
        self.assertFalse(empty["both_sample_minimum_met"])
        self.assertIsNone(report["live_probability"])
        self.assertFalse(report["execution_enabled"])

    def test_reset_boundary_preserved_in_every_policy(self):
        a=dict(first_observed=100,last_observed=146,
               policies={k:[candidate(140)] for k in POLICIES},quotes=[quote(141),quote(142)])
        b=dict(first_observed=146,last_observed=220,
               policies={k:[] for k in POLICIES},quotes=[quote(147,110,111)])
        r=compare_segments([a,b],**settings())
        for v in r["policies"].values():
            out=v["evaluation"]["out_of_sample"]["overall"]
            self.assertEqual(out["censored"],1)
            self.assertEqual(out["targets"],0)

    def test_earlier_holdout_not_affected_by_future_prices(self):
        s=fixture()
        s["policies"]={k:s["candidates"] for k in POLICIES}
        r=compare_segments([s],**settings())
        s["quotes"][-1]=quote(207,94,95)
        r2=compare_segments([s],**settings())
        for k in POLICIES:
            self.assertEqual(r["policies"][k]["evaluation"]["folds"][0],r2["policies"][k]["evaluation"]["folds"][0])


class JournalComparisonTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"feed.sqlite"

    def write(self,invalid=False):
        with Journal(self.path) as j:
            for t in range(100,221):
                if t in (100,160):
                    j.append("X","feed_reset",t,{"reason":"session_start" if t==100 else "feed_interrupted"},observed_ts=t)
                bid=110 if t in (142,182) else 99
                j.append("X","book",t,{"buy":[dict(price=bid,size=1)],
                         "sell":[dict(price=bid if invalid and t==110 else bid+1,size=1)]},observed_ts=t)
                if t in (100,160):
                    j.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)

    def test_pinned_replay_and_no_cross_policy_dedup(self):
        self.write()
        before=self.path.read_bytes()
        class FakePipeline:
            def __init__(self,*args):
                self.t=0
            def ingest(self,event):
                self.t=event["observed_ts"]
            def research_snapshot(self):
                c=candidate(self.t) if self.t in (140,180) else None
                return dict(candidate=c,comparison_candidates={k:c for k in POLICIES if k!="full"})
        with patch("research_replay.Pipeline",FakePipeline):
            r=run(self.path,"X",1,cadence=1,**settings())
        self.assertTrue(r["eligible"])
        self.assertFalse(r["audit"]["basic_quality_check"])
        self.assertEqual(len(r["segments"]),2)
        for v in r["evaluation"]["policies"].values():
            self.assertEqual(v["evaluation"]["out_of_sample"]["overall"]["targets"],2)
        self.assertEqual(before,self.path.read_bytes())

    def test_actual_pipeline_no_invented_warmup_candidates(self):
        self.write()
        r=run(self.path,"X",1,cadence=1,**settings())
        self.assertTrue(r["eligible"])
        for v in r["evaluation"]["policies"].values():
            self.assertEqual(v["evaluation"]["out_of_sample"]["overall"]["total"],0)

    def test_other_global_audit_error_blocks_all_variants(self):
        self.write(invalid=True)
        r=run(self.path,"X",1,cadence=1,**settings())
        self.assertFalse(r["eligible"])
        self.assertNotIn("evaluation",r)
        self.assertIn("invalid_book_payload",r["audit"]["issues"])
