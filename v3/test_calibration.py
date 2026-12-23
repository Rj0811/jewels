import math
import unittest
from calibration import fit,forecast,score,summarize
from test_walk_forward import evaluate,fixture


def row(t,status="target",model="trend",segment=0):
    return dict(model=model,segment=segment,observed_ts=t,label_available_ts=t+5,
                exit_ts=None if status=="censored" else t+1,status=status)

def train(rows,**kw):
    args=dict(cutoff=100,min_samples=2,max_censor_rate=.10)
    args.update(kw)
    return fit(rows,**args)

def holdout(fitted,rows,fold=1,end=200):
    return score(fitted,rows,fold=fold,holdout_end=end)

def summary(records,**kw):
    args=dict(min_samples=2,max_censor_rate=.10,min_folds=1)
    args.update(kw)
    return summarize(records,**args)


class CalibrationTests(unittest.TestCase):
    def test_smoothed_model_probability_and_pooled_baseline(self):
        fitted=train([row(10),row(20,"stop"),row(30,"timeout"),
                      row(40,model="sweep"),row(50,model="sweep")])
        self.assertAlmostEqual(forecast(fitted,"trend"),2/5)
        self.assertAlmostEqual(forecast(fitted,"sweep"),3/4)
        self.assertAlmostEqual(fitted["pooled_development_baseline"]["research_probability"],4/7)
        self.assertIsNone(fitted["live_probability"])

    def test_abstain_for_unseen_or_insufficient_model(self):
        fitted=train([row(10),row(20),row(30,model="sweep")])
        self.assertIsNone(forecast(fitted,"sweep"))
        self.assertIsNone(forecast(fitted,"unknown"))
        self.assertTrue(fitted["models"]["trend"]["eligible"])
        records=holdout(fitted,[row(110,model="sweep"),row(120,model="missing")])
        out=summary(records)["overall"]
        self.assertEqual(out["abstained"],2)
        self.assertEqual(out["scored"],0)
        self.assertIsNone(out["brier_score"])
        self.assertFalse(out["minimum_evidence_met"])

    def test_censor_gate_and_bounds(self):
        fitted=train([row(10),row(20,"stop"),row(30,"censored")])
        est=fitted["models"]["trend"]
        self.assertFalse(est["eligible"])
        self.assertIsNone(est["research_probability"])
        self.assertEqual(est["all_attempts_target_rate_bounds"],[1/3,2/3])
        relaxed=train([row(10),row(20,"stop"),row(30,"censored")],max_censor_rate=.5)
        self.assertEqual(forecast(relaxed,"trend"),.5)

    def test_known_scores_and_reliability(self):
        fitted=train([row(10),row(20,"stop")])
        scores=holdout(fitted,[row(110),row(120,"timeout")])
        r=summary(scores)["overall"]
        self.assertAlmostEqual(r["brier_score"],.25)
        self.assertAlmostEqual(r["log_loss"],math.log(2))
        self.assertEqual(r["mean_forecast"],.5)
        self.assertEqual(r["observed_target_rate"],.5)
        self.assertAlmostEqual(r["expected_calibration_error"],0)
        self.assertEqual(r["reliability_bins"][5]["count"],2)
        self.assertEqual(r["paired_baseline"]["brier_skill"],0)
        self.assertTrue(r["minimum_evidence_met"])

    def test_uncertainty_for_all_targets_is_not_certainty(self):
        fitted=train([row(10),row(20)])
        est=fitted["models"]["trend"]
        low,high=est["completed_target_rate_wilson_iid_only"]
        self.assertLess(low,1)
        self.assertAlmostEqual(high,1)
        self.assertLess(est["research_probability"],1)
        self.assertIsNone(summary([])["overall"]["scored_target_rate_wilson_iid_only"])

    def test_holdout_label_changes_do_not_change_prediction(self):
        fitted=train([row(10),row(20)])
        a=holdout(fitted,[row(110)])[0]
        b=holdout(fitted,[row(110,"stop")])[0]
        self.assertEqual(a["research_probability"],b["research_probability"])
        self.assertNotEqual(a["target_label"],b["target_label"])

    def test_censored_holdout_is_not_a_failure_label(self):
        fitted=train([row(10),row(20)])
        r=summary(holdout(fitted,[row(110),row(120,"censored")]))["overall"]
        self.assertEqual(r["forecasted"],2)
        self.assertEqual(r["scored"],1)
        self.assertEqual(r["censored_forecasts"],1)
        self.assertEqual(r["observed_target_rate"],1)
        self.assertEqual(r["forecast_attempt_target_rate_bounds"],[.5,1])
        self.assertFalse(r["minimum_evidence_met"])

    def test_temporal_guards(self):
        for t in (95,100,101):
            with self.assertRaises(ValueError):
                train([row(t)])
        fitted=train([row(10),row(20)])
        for t in (99,195,200):
            with self.assertRaises(ValueError):
                holdout(fitted,[row(t)])

    def test_reject_duplicate_or_malformed_labels(self):
        with self.assertRaises(ValueError):
            train([row(10),row(10)])
        invalid=row(10)
        invalid["exit_ts"]=16
        with self.assertRaises(ValueError):
            train([invalid])
        with self.assertRaises(ValueError):
            train([row(10,"unknown")])

    def test_pooled_fold_gate_and_dedup(self):
        fitted=train([row(10),row(20)])
        one=holdout(fitted,[row(110),row(120)],fold=1)
        two=holdout(fitted,[row(130),row(140)],fold=2)
        self.assertFalse(summary(one,min_folds=2)["overall"]["minimum_evidence_met"])
        self.assertTrue(summary(one+two,min_folds=2)["overall"]["minimum_evidence_met"])
        with self.assertRaises(ValueError):
            summary(one+one)

    def test_empty_data_and_per_model_evidence(self):
        out=summary([])
        self.assertIsNone(out["overall"]["log_loss"])
        self.assertFalse(out["overall"]["minimum_evidence_met"])
        self.assertIsNone(out["live_probability"])
        self.assertFalse(out["execution_enabled"])

    def test_comparison_is_on_paired_forecasts(self):
        fitted=train([row(10),row(20),row(30,"stop",model="sweep"),row(40,"stop",model="sweep")])
        records=holdout(fitted,[row(110),row(120,"stop",model="sweep")])
        pair=summary(records)["overall"]["paired_baseline"]
        self.assertEqual(pair["count"],2)
        self.assertAlmostEqual(pair["model"]["brier_score"],.0625)
        self.assertAlmostEqual(pair["baseline"]["brier_score"],.25)
        self.assertAlmostEqual(pair["brier_skill"],.75)


class WalkForwardCalibrationTests(unittest.TestCase):
    def test_each_fold_uses_only_its_development_labels(self):
        r=evaluate([fixture()],calibrate=True,min_samples=1,calibration_min_folds=2)
        a,b=r["folds"]
        self.assertEqual(a["calibration"]["development_fit"]["cutoff"],140)
        self.assertEqual(b["calibration"]["development_fit"]["cutoff"],180)
        self.assertEqual(a["calibration"]["development_fit"]["models"]["trend"]["complete"],1)
        self.assertEqual(b["calibration"]["development_fit"]["models"]["trend"]["complete"],1)
        oos=r["calibration"]["overall"]
        self.assertEqual(oos["attempted"],3)
        self.assertEqual(oos["forecasted"],2)
        self.assertEqual(oos["abstained"],1)
        self.assertEqual(oos["scored_folds"],2)
        self.assertAlmostEqual(oos["brier_score"],((1/3)**2+(2/3)**2)/2)
        self.assertIsNone(r["live_probability"])
        self.assertFalse(r["policy_fitted"])

    def test_later_holdout_cannot_change_earlier_fit(self):
        s=fixture()
        a=evaluate([s],calibrate=True,min_samples=1)["folds"][0]["calibration"]
        s["quotes"][-1]["bid"]=94
        s["quotes"][-1]["ask"]=95
        b=evaluate([s],calibrate=True,min_samples=1)["folds"][0]["calibration"]
        self.assertEqual(a,b)

    def test_default_validation_stays_uncalibrated(self):
        self.assertNotIn("calibration",evaluate([fixture()]))

    def test_calibration_respects_minimum_samples(self):
        r=evaluate([fixture()],calibrate=True,min_samples=100)
        self.assertEqual(r["calibration"]["overall"]["forecasted"],0)
        self.assertFalse(r["calibration"]["overall"]["minimum_evidence_met"])
