"""Prespecified, offline market-data validation campaign with a reserved final holdout."""
import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

import exit_optimization
import position_comparison
import qualification
import recording_readiness
import research_runner
import stress_test
import walk_forward


RESEARCH_KEYS = set("start end train_seconds test_seconds cost_points target stop horizon max_gap min_samples cadence calibration_max_censor_rate calibration_min_folds entry_latency max_book_gap min_closed".split())
PAPER_KEYS = set("target stop cadence entry_latency max_book_gap min_closed".split())
PLAN_KEYS = {"symbol", "tick", "source_label", "research", "paper_config", "criteria",
             "reserved_holdout", "reserved_policy", "max_trade_gap", "stress_plan", "exit_plan"}


def check_plan(plan):
    if not isinstance(plan, dict) or set(plan) != PLAN_KEYS:
        raise ValueError("all campaign settings must be explicitly prespecified")
    if not isinstance(plan["source_label"], str) or not plan["source_label"].strip():
        raise ValueError("recording provenance label required")
    r, h = plan["research"], plan["reserved_holdout"]
    if not isinstance(r, dict) or set(r) != RESEARCH_KEYS or not isinstance(h, dict) or set(h) != {"start", "end"}:
        raise ValueError("explicit development and reserved holdout settings required")
    if not all(type(v) in (int, float) and math.isfinite(v) for v in [*r.values(), *h.values(), plan["tick"], plan["max_trade_gap"]]):
        raise ValueError("finite numeric campaign settings required")
    common = {k:r[k] for k in ("start", "end", "train_seconds", "test_seconds", "cost_points", "horizon", "max_gap", "min_samples", "cadence")}
    paper = {k:r[k] for k in PAPER_KEYS-{"cadence"}}
    cal = {k:r[k] for k in ("calibration_max_censor_rate", "calibration_min_folds")}
    research_runner._check_inputs(plan["symbol"], plan["tick"], plan["paper_config"], common, cal, paper)
    folds, embargo = walk_forward._settings(**{k:v for k,v in common.items() if k!="cadence"})
    if folds < 2 or not r["end"] + embargo <= h["start"] < h["end"]:
        raise ValueError("require at least two development folds and a disjoint, embargoed reserved holdout")
    if plan["max_trade_gap"] <= 0 or r["max_book_gap"] > 5:
        raise ValueError("invalid campaign continuity limits")
    qualification.check_thresholds(plan["criteria"])
    stress_test.parse_plan(plan["stress_plan"])
    exit_optimization.settings(plan["exit_plan"])
    exit_optimization.fold_plan(r["start"], r["end"], plan["exit_plan"])
    policies = position_comparison.parse_plan({"policies":[plan["reserved_policy"]]})
    if not any(row == plan["reserved_policy"] for row in plan["exit_plan"]["policies"]):
        raise ValueError("reserved candidate must be prespecified in the development exit plan")
    return policies[0][0]


def run(path, out, plan, *, progress=None):
    """Pin once, isolate development rows, never select a winner from the reserved holdout."""
    name = check_plan(plan)
    # Detach from caller mutation and validate JSON before publication.
    plan = json.loads(json.dumps(plan, allow_nan=False))
    path, out = Path(path), Path(out)
    if not path.is_file():
        raise ValueError("recording does not exist")
    out.mkdir(exist_ok=False)
    notify = progress or (lambda msg: None)
    symbol, tick, cfg = plan["symbol"], plan["tick"], plan["paper_config"]
    r, h = plan["research"], plan["reserved_holdout"]
    report = dict(schema_version=1, mode="offline_validation_campaign", symbol=symbol,
                  source_label=plan["source_label"], provenance_verified=False, plan=plan,
                  reserved_policy_name=name, policy_selection="explicitly prespecified; no holdout-driven selection",
                  status="blocked", stages={}, files={}, execution_enabled=False, live_probability=None,
                  completeness_verified=False, live_trading_ready=False)
    def publish(key, value):
        p = out/(key+".json")
        research_runner.write_json(p, value)
        report["files"][key] = dict(name=p.name, sha256=research_runner.digest(p))
    def finish():
        research_runner.write_json(out/"campaign.json", report)
        return report
    paper = {k:r[k] for k in PAPER_KEYS}
    dev = dict(start=r["start"], end=r["end"], **paper)
    ready_settings = dict(start=r["start"], end=h["end"], train_seconds=r["train_seconds"],
                          test_seconds=r["test_seconds"], horizon=r["horizon"], max_book_gap=r["max_book_gap"],
                          max_trade_gap=plan["max_trade_gap"])
    try:
        with TemporaryDirectory(prefix=".campaign-", dir=out) as tmp:
            frozen, development = Path(tmp)/"full.sqlite", Path(tmp)/"development.sqlite"
            notify("Pinning source journal")
            report["snapshot"] = research_runner.snapshot(path, frozen, symbol)
            coverage = recording_readiness.inspect(frozen, symbol, **ready_settings)
            publish("readiness", coverage)
            report["stages"]["readiness"] = coverage["status"]
            if coverage["status"] != "coverage_ready":
                return finish()
            # Development engines cannot query any reserved observations, even indirectly.
            research_runner.snapshot(frozen, development, symbol)
            with closing(sqlite3.connect(development)) as db:
                with db:
                    db.execute("DELETE FROM events WHERE observed_ts >= ?", (h["start"],))
                db.execute("VACUUM")
                report["development_last_observed"] = db.execute(
                    "SELECT MAX(observed_ts) FROM events WHERE symbol=?", (symbol,)).fetchone()[0]
            report["development_sha256"] = research_runner.digest(development)
            notify("Running isolated development research")
            bundle = research_runner.run(development, out/"development", symbol, tick, cfg, **r, progress=notify)
            report["files"]["development"] = dict(name="development/manifest.json",
                sha256=research_runner.digest(out/"development"/"manifest.json"))
            report["stages"]["development"] = "evaluated" if bundle["evidence_gates_met"] else "insufficient"
            if not bundle["pipeline_completed"]:
                raise ValueError("development pipeline error")
            q = qualification.qualify(out/"development", symbol, plan["criteria"])
            publish("qualification", q)
            report["stages"]["qualification"] = "passed" if q["offline_criteria_passed"] else "not_passed"
            notify("Running development stress tests")
            stress = stress_test.run(development, symbol, tick, cfg, plan["stress_plan"], **dev, work_dir=tmp, progress=notify)
            publish("stress", stress)
            report["stages"]["stress"] = "evaluated" if stress["all_scenarios_evaluated"] and stress["all_bootstraps_evaluated"] else "insufficient"
            if any(row["status"]=="error" for row in stress["scenarios"]):
                raise ValueError("stress scenario error")
            notify("Running development exit optimization")
            opt = exit_optimization.run(development, symbol, tick, cfg, plan["exit_plan"],
                  **{k:v for k,v in dev.items() if k!="min_closed"}, work_dir=tmp, progress=notify)
            publish("exit_optimization", opt)
            s = opt["summary"]
            report["stages"]["exit_optimization"] = "evaluated" if s["all_paired_evaluated"] and s["fully_evaluated_development_folds"]==s["planned_folds"] else "insufficient"
            # Do not consume the reserved interval for an underqualified development run.
            if not (q["offline_criteria_passed"] and all(report["stages"][k]=="evaluated" for k in
                    ("development", "stress", "exit_optimization"))):
                report["stages"]["reserved_holdout"] = "not_evaluated"
                report["status"] = "insufficient_or_criteria_not_met"
                return finish()
            notify("Comparing fixed and prespecified policy on reserved holdout")
            comparison = position_comparison.run(frozen, symbol, tick, cfg, {"policies":[plan["reserved_policy"]]},
                                                **h, **paper, work_dir=tmp)
            publish("reserved_holdout", comparison)
            report["stages"]["reserved_holdout"] = "evaluated" if comparison["all_policies_evaluated"] else "insufficient"
            report["status"] = ("evaluated" if all(report["stages"][k]=="evaluated" for k in
                ("development", "stress", "exit_optimization", "reserved_holdout")) and q["offline_criteria_passed"]
                else "insufficient_or_criteria_not_met")
    except (ValueError, OSError, TypeError, KeyError, ArithmeticError, sqlite3.Error) as exc:
        report.update(status="error", error=f"{type(exc).__name__}: {exc}")
    return finish()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("db", "plan", "out"):
        p.add_argument("--"+k, required=True)
    a = p.parse_args()
    try:
        report = run(a.db, a.out, json.loads(Path(a.plan).read_text()), progress=lambda s: print(s, file=sys.stderr))
    except (ValueError, OSError, TypeError, KeyError) as exc:
        p.error(str(exc))
    print(json.dumps({"status":report["status"], "out":a.out, "execution_enabled":False}))
    return 0 if report["status"]=="evaluated" else 1


if __name__ == "__main__":
    sys.exit(main())
