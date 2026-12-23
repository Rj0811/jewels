import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from regime_attribution import capture,validate,unknown
from regime import classify
from test_regime import bars
from test_walk_forward import evaluate,fixture,candidate
from research_policies import POLICIES
from ablation import compare_segments,run as ablate
from walk_forward import walk_forward
from journal import Journal


def context(t,regime="bullish_trend",volatility="normal"):
    return dict(regime=regime,volatility=volatility,as_of_ts=t,bar_close_ts=t//60*60)


def tagged_fixture():
    s=fixture()
    tags={110:context(110),140:context(140,"bullish_trend","expansion"),
          145:context(145,"balanced","compression"),170:context(170,"choppy","expansion"),
          180:context(180,"bearish_trend"),205:context(205,"balanced","compression")}
    for c in s["candidates"]:
        c["regime_context"]=tags[c["observed_ts"]]
    s["regime_observations"]=list(tags.values())+[context(210,"transition"),unknown(215)]
    return s


class ContextTests(unittest.TestCase):
    def test_actual_classifier_closed_bar_context(self):
        b=bars()
        r=classify(b,3660)
        result=capture({"regime":r},3660,b[-1].ts)
        self.assertEqual(result["regime"],"bullish_trend")
        self.assertEqual(result["bar_close_ts"],3660)
        self.assertEqual(validate(result,3660),result)

    def test_stale_future_and_missing_context_unknown(self):
        for bar_start in (None,120,0,61):
            self.assertEqual(capture({"regime":{"regime":"bullish_trend","volatility":"normal"}},140,bar_start),unknown(140))
        self.assertEqual(capture({},140,60),unknown(140))
        self.assertEqual(capture({"regime":{"regime":"unknown","volatility":"unknown"}},140,60),unknown(140))

    def test_provided_invalid_context_rejected(self):
        valid=context(140)
        for change in (dict(as_of_ts=141),dict(bar_close_ts=180),dict(bar_close_ts=60),
                       dict(volatility="unknown"),dict(regime="future_regime"),dict(bar_close_ts=119)):
            with self.subTest(change=change),self.assertRaises(ValueError):
                validate(dict(valid,**change),140)


class RegimeAttributionTests(unittest.TestCase):
    def test_outcomes_by_regime_volatility_and_model(self):
        r=evaluate([tagged_fixture()])
        g=r["out_of_sample"]["regime_performance"]
        self.assertEqual(g["by_regime"]["bullish_trend"]["targets"],1)
        self.assertEqual(g["by_regime"]["bearish_trend"]["stops"],1)
        self.assertEqual(g["by_regime"]["balanced"]["targets"],1)
        self.assertEqual(g["by_volatility"]["expansion"]["targets"],1)
        self.assertEqual(g["by_regime_volatility"]["balanced/compression"]["targets"],1)
        self.assertEqual(g["by_model_regime"]["sweep"]["balanced"]["targets"],1)
        self.assertEqual(g["by_model_volatility"]["trend"]["normal"]["stops"],1)
        self.assertEqual(g["by_regime"]["balanced"]["candidate_count"],2)
        self.assertEqual(g["by_regime"]["balanced"]["skipped_overlap"],1)
        self.assertEqual(g["by_regime"]["choppy"]["purged_boundary"],1)
        self.assertEqual(g["by_regime"]["transition"]["candidate_count"],0)
        self.assertIsNone(g["by_regime"]["transition"]["mean_net_points"])
        self.assertFalse(g["by_regime"]["bullish_trend"]["sample_minimum_met"])
        self.assertTrue(r["out_of_sample"]["overall"]["sample_minimum_met"])

    def test_holdout_only_snapshot_coverage_and_candidate_reconciliation(self):
        r=evaluate([tagged_fixture()])
        g=r["out_of_sample"]["regime_performance"]
        self.assertTrue(g["snapshot_coverage_tracked"])
        self.assertEqual(g["observed_snapshot_count"],7)
        self.assertEqual(g["unknown_snapshot_count"],1)
        self.assertEqual(g["by_regime"]["transition"]["observed_snapshot_count"],1)
        self.assertEqual(g["by_regime"]["unknown"]["observed_snapshot_count"],1)
        self.assertEqual(g["candidate_count"],5)
        self.assertEqual(sum(b["total"] for b in g["by_regime"].values()),r["out_of_sample"]["overall"]["total"])
        for b in g["by_regime"].values():
            self.assertEqual(b["candidate_count"],b["total"]+b["purged_boundary"]+b["skipped_overlap"])
        self.assertEqual(sum(b["observed_snapshot_count"] for b in g["by_regime"].values()),7)

    def test_missing_context_never_inferred_from_outcome(self):
        r=evaluate([fixture()])
        g=r["out_of_sample"]["regime_performance"]
        self.assertEqual(set(g["by_regime"]),{"unknown"})
        self.assertEqual(g["by_regime"]["unknown"]["total"],3)
        self.assertFalse(g["snapshot_coverage_tracked"])
        self.assertIsNone(g["observed_snapshot_count"])

    def test_future_context_cannot_change_earlier_fold(self):
        s=tagged_fixture()
        a=evaluate([s])["folds"][0]
        s["candidates"][-1]["regime_context"]=context(205,"bullish_trend","expansion")
        s["regime_observations"][-3]=context(205,"bullish_trend","expansion")
        self.assertEqual(a,evaluate([s])["folds"][0])

    def test_bad_context_rejected_even_if_boundary_purged(self):
        s=tagged_fixture()
        s["candidates"][3]["regime_context"]["bar_close_ts"]=180
        with self.assertRaisesRegex(ValueError,"noncausal"):
            evaluate([s])

    def test_regime_observation_out_of_order_rejected(self):
        s=tagged_fixture()
        s["regime_observations"].reverse()
        with self.assertRaisesRegex(ValueError,"observation order"):
            evaluate([s])

    def test_snapshot_only_regime_empty_metrics(self):
        s=tagged_fixture()
        s["candidates"]=[]
        g=evaluate([s])["out_of_sample"]["regime_performance"]
        self.assertEqual(g["by_regime"]["bearish_trend"]["observed_snapshot_count"],1)
        self.assertEqual(g["by_regime"]["bearish_trend"]["complete"],0)
        self.assertIsNone(g["by_regime"]["bearish_trend"]["observed_target_rate"])
        self.assertFalse(g["by_regime"]["bearish_trend"]["sample_minimum_met"])

    def test_ablation_differences_by_regime_use_matching_window_groups(self):
        s=tagged_fixture()
        s["policies"]={k:s["candidates"] for k in POLICIES}
        s["policies"]["no_liquidity_confirmation"]=[c for c in s["candidates"] if c["observed_ts"]!=180]
        r=compare_segments([s],start=100,end=220,train_seconds=40,test_seconds=40,
                           horizon=6,max_gap=2,cost_points=.5,min_samples=1)
        v=r["policies"]["no_liquidity_confirmation"]["regime_comparisons"]
        self.assertEqual(v["by_regime"]["bearish_trend"]["complete_count_difference"],-1)
        self.assertIsNone(v["by_regime"]["bearish_trend"]["mean_net_points_difference"])
        self.assertEqual(v["by_regime_volatility"]["bullish_trend/expansion"]["target_rate_difference"],0)
        self.assertEqual(r["policies"]["full"]["evaluation"]["out_of_sample"]["regime_performance"]["observed_snapshot_count"],7)


class JournalAttributionTests(unittest.TestCase):
    def test_causal_replay_context_shared_between_all_policies(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"feed.sqlite"
            with Journal(path) as j:
                for t in range(100,221):
                    if t in (100,160):
                        j.append("X","feed_reset",t,{"reason":"session_start" if t==100 else "feed_interrupted"},observed_ts=t)
                    bid=110 if t in (142,182) else 99
                    j.append("X","book",t,{"buy":[dict(price=bid,size=1)],"sell":[dict(price=bid+1,size=1)]},observed_ts=t)
                    if t in (100,160):
                        j.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)
            before=path.read_bytes()
            class FakePipeline:
                def __init__(self,*args):
                    self.t=0
                    self.last_regime_bar=None
                def ingest(self,event):
                    self.t=event["observed_ts"]
                    self.last_regime_bar=self.t//60*60-60
                def snapshot(self):
                    c=candidate(self.t) if self.t in (140,180) else None
                    return dict(candidate=c,regime=dict(regime="bullish_trend" if self.t<160 else "bearish_trend",volatility="normal"))
                def research_snapshot(self):
                    s=self.snapshot()
                    s["comparison_candidates"]={k:s["candidate"] for k in POLICIES if k!="full"}
                    return s
            args=dict(start=100,end=220,train_seconds=40,test_seconds=40,horizon=6,
                      max_gap=2,cost_points=.5,min_samples=1,cadence=1)
            with patch("research_replay.Pipeline",FakePipeline):
                w=walk_forward(path,"X",1,**args)
                a=ablate(path,"X",1,**args)
            g=w["evaluation"]["out_of_sample"]["regime_performance"]
            self.assertEqual(g["by_regime"]["bullish_trend"]["targets"],1)
            self.assertEqual(g["by_regime"]["bearish_trend"]["targets"],1)
            for policy in a["evaluation"]["policies"].values():
                self.assertEqual(policy["evaluation"]["out_of_sample"]["regime_performance"],g)
            self.assertEqual(before,path.read_bytes())
            self.assertFalse(w["execution_enabled"])

    def test_closed_bar_regime_observed_during_trade_warmup(self):
        from contextlib import closing
        import sqlite3
        from research_replay import replay_connection
        base=1800000000
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"history.sqlite"
            with Journal(path) as j:
                for i in range(61):
                    t=base-(61-i)*60
                    p=1000+i
                    j.append("X","bar",t,dict(interval=60,open=p,high=p+1,low=p-1,close=p),observed_ts=base)
                j.append("X","trade",base,dict(price=1060,size=1,side="buy"),observed_ts=base)
                j.append("X","book",base+5,{"buy":[dict(price=1059,size=1)],"sell":[dict(price=1060,size=1)]},observed_ts=base+5)
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
                db.execute("BEGIN")
                r=replay_connection(db,"X",1,segments=True,regime_tracking=True)
            s=r["segments"][0]
            self.assertTrue(s["eligible"])
            self.assertEqual(s["candidates"],[])
            self.assertEqual(s["regime_observations"][-1]["regime"],"bullish_trend")
            self.assertEqual(s["regime_observations"][-1]["as_of_ts"],base+5)
