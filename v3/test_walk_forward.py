import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from journal import Journal
from walk_forward import evaluate_segments,walk_forward,_quote


def candidate(t,model="trend",trigger=None):
    return dict(model=model,side="BUY",observed_ts=t,trigger_ts=t if trigger is None else trigger,
                entry_reference=100,target_reference=110,stop_reference=95)

def quote(t,bid=99,ask=100):
    return dict(ts=t,bid=bid,ask=ask)

def segment(first=100,last=220,candidates=(),quotes=()):
    return dict(first_observed=first,last_observed=last,candidates=list(candidates),quotes=list(quotes))

def evaluate(segments,**overrides):
    args=dict(start=100,end=220,train_seconds=40,test_seconds=40,cost_points=.5,
              horizon=6,max_gap=2,min_samples=2)
    args.update(overrides)
    return evaluate_segments(segments,**args)

def fixture():
    return segment(candidates=[candidate(t,"sweep" if t==205 else "trend") for t in (110,140,145,170,180,205)],
                   quotes=[quote(111),quote(112,110,111),quote(141),quote(142,110,111),
                           quote(181),quote(182,94,95),quote(206),quote(207,110,111)])


class WalkForwardTests(unittest.TestCase):
    def test_rolling_windows_and_out_of_sample_pool(self):
        r=evaluate([fixture()])
        self.assertEqual(r["evaluated_folds"],2)
        a,b=r["folds"]
        self.assertEqual((a["development_start"],a["holdout_start"],a["holdout_end"]),(100,140,180))
        self.assertEqual((b["development_start"],b["holdout_start"],b["holdout_end"]),(140,180,220))
        self.assertEqual(b["development"]["overall"],a["holdout"]["overall"])
        self.assertEqual(a["holdout"]["purged_boundary"],1)
        self.assertEqual(a["holdout"]["skipped_overlap"],1)
        out=r["out_of_sample"]["overall"]
        self.assertEqual((out["targets"],out["stops"],out["total"]),(2,1,3))
        self.assertAlmostEqual(out["completed_net_points"],12.5)
        self.assertAlmostEqual(out["completed_max_drawdown_points"],6.5)
        self.assertEqual(r["out_of_sample"]["models"]["sweep"]["targets"],1)
        self.assertTrue(r["sample_minimum_met"])
        self.assertFalse(r["policy_fitted"])
        self.assertIsNone(r["live_probability"])
        self.assertFalse(r["execution_enabled"])

    def test_future_quotes_do_not_change_earlier_fold(self):
        s=fixture()
        a=evaluate([s])["folds"][0]
        s["quotes"][-1]=quote(207,94,95)
        self.assertEqual(a,evaluate([s])["folds"][0])

    def test_purge_before_boundary_even_if_early_target(self):
        s=segment(candidates=[candidate(130),candidate(170)],
                  quotes=[quote(131),quote(132,110,111),quote(171),quote(172,110,111)])
        r=evaluate([s])
        self.assertEqual(r["folds"][0]["development"]["purged_boundary"],1)
        self.assertEqual(r["folds"][0]["holdout"]["purged_boundary"],1)
        self.assertEqual(r["out_of_sample"]["overall"]["total"],0)

    def test_reset_censors_without_cross_segment_quotes(self):
        a=segment(100,146,[candidate(140)],[quote(141),quote(142)])
        b=segment(146,220,[],[quote(147,110,111)])
        r=evaluate([a,b])
        self.assertEqual(r["out_of_sample"]["overall"]["censored"],1)
        self.assertEqual(r["out_of_sample"]["overall"]["targets"],0)
        self.assertIsNone(r["out_of_sample"]["overall"]["completed_net_points"])

    def test_same_timestamp_quote_not_used_for_entry(self):
        s=segment(candidates=[candidate(140)],quotes=[quote(140),quote(141,110,111),quote(142,110,111)])
        r=evaluate([s])
        self.assertEqual(r["out_of_sample"]["overall"]["censored"],1)

    def test_stale_quote_is_censoring_barrier(self):
        e=dict(kind="quote",observed_ts=142,exchange_ts=139,payload=dict(bid=110,ask=111))
        s=segment(candidates=[candidate(140)],quotes=[quote(141),_quote(e,2),quote(143,110,111)])
        self.assertEqual(evaluate([s])["out_of_sample"]["overall"]["censored"],1)

    def test_delayed_pre_signal_quote_censors(self):
        earlier=dict(kind="quote",observed_ts=141,exchange_ts=139.5,payload=dict(bid=99,ask=100))
        s=segment(candidates=[candidate(140)],quotes=[_quote(earlier,2),quote(142,110,111)])
        self.assertEqual(evaluate([s])["out_of_sample"]["overall"]["censored"],1)

    def test_partial_recording_not_evaluated_as_full_holdout(self):
        s=fixture()
        s["last_observed"]=210
        r=evaluate([s])
        self.assertEqual(r["evaluated_folds"],1)
        self.assertEqual(r["folds"][1]["status"],"insufficient_recorded_span")
        self.assertFalse(r["sample_minimum_met"])

    def test_empty_samples_are_not_zero_returns_or_probability(self):
        r=evaluate([segment()])
        out=r["out_of_sample"]["overall"]
        self.assertEqual(out["total"],0)
        self.assertIsNone(out["completed_net_points"])
        self.assertIsNone(out["observed_target_rate"])
        self.assertFalse(r["sample_minimum_met"])

    def test_coverage_reports_disconnection_span(self):
        r=evaluate([segment(100,150),segment(160,220)])
        self.assertEqual(r["folds"][0]["holdout"]["uncovered_span_seconds"],10)

    def test_invalid_config_and_event_order(self):
        for overrides in (dict(cost_points=-1),dict(horizon=40),dict(end=130),dict(test_seconds=float("nan"))):
            with self.subTest(overrides=overrides),self.assertRaises(ValueError):
                evaluate([fixture()],**overrides)
        with self.assertRaises(ValueError):
            evaluate([segment(candidates=[candidate(180),candidate(140)])])
        with self.assertRaises(ValueError):
            evaluate([segment(candidates=[candidate(140,trigger=141)])])
        with self.assertRaises(ValueError):
            evaluate([segment(candidates=[candidate(140),candidate(140)])])


class JournalWalkForwardTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"test.sqlite"

    def run_walk(self):
        return walk_forward(self.path,"X",1,start=100,end=220,train_seconds=40,test_seconds=40,
                            horizon=6,max_gap=2,cost_points=.5,min_samples=2,cadence=1)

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
            # Stored candidates must not be treated as newly regenerated signals.
            j.append("X","candidate",220,candidate(220),observed_ts=220)

    def test_real_journal_pinned_read_only_and_segment_audit(self):
        self.write()
        before=self.path.read_bytes()
        class FakePipeline:
            def __init__(self,*args):
                self.t=0
            def ingest(self,event):
                self.t=event["observed_ts"]
            def snapshot(self):
                return {"candidate":candidate(self.t) if self.t in (140,180) else None}
        with patch("research_replay.Pipeline",FakePipeline):
            r=self.run_walk()
        self.assertTrue(r["eligible"])
        self.assertFalse(r["audit"]["basic_quality_check"])
        self.assertEqual(len(r["segments"]),2)
        self.assertEqual(r["evaluation"]["out_of_sample"]["overall"]["targets"],2)
        self.assertEqual(before,self.path.read_bytes())
        self.assertFalse(r["execution_enabled"])

    def test_optional_calibration_integrates_with_read_only_replay(self):
        self.write()
        before=self.path.read_bytes()
        class FakePipeline:
            def __init__(self,*args):
                self.t=0
            def ingest(self,event):
                self.t=event["observed_ts"]
            def snapshot(self):
                return {"candidate":candidate(self.t) if self.t in (110,140,180) else None}
        with patch("research_replay.Pipeline",FakePipeline):
            r=walk_forward(self.path,"X",1,start=100,end=220,train_seconds=40,test_seconds=40,
                           horizon=6,max_gap=2,cost_points=.5,min_samples=1,cadence=1,
                           calibrate=True,calibration_min_folds=2)
        self.assertTrue(r["eligible"])
        c=r["evaluation"]["calibration"]
        self.assertEqual(c["overall"]["forecasted"],2)
        self.assertEqual(c["overall"]["scored"],2)
        self.assertEqual(c["overall"]["scored_folds"],2)
        self.assertIsNone(c["live_probability"])
        self.assertEqual(before,self.path.read_bytes())

    def test_unmodified_pipeline_does_not_invent_warmup_signals(self):
        self.write()
        r=self.run_walk()
        self.assertTrue(r["eligible"])
        self.assertEqual(r["evaluation"]["out_of_sample"]["overall"]["total"],0)
        self.assertFalse(r["evaluation"]["sample_minimum_met"])

    def test_invalid_global_audit_blocks_evaluation(self):
        self.write(invalid=True)
        r=self.run_walk()
        self.assertFalse(r["eligible"])
        self.assertNotIn("evaluation",r)
        self.assertIn("invalid_book_payload",r["audit"]["issues"])

    def test_missing_db_not_created(self):
        import sqlite3
        with self.assertRaises(sqlite3.OperationalError):
            self.run_walk()
        self.assertFalse(self.path.exists())
