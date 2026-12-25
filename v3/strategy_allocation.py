"""Offline rolling strategy allocation with one shared conservative exposure slot."""
import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import closing
from itertools import combinations
import json
import math
import os
from pathlib import Path
from statistics import correlation as pearson
import re
import sqlite3
import tempfile

from production_status import finite, flag_contract, read_object
from quality_validation import COMPLETE, EVALUATED, MAX_CANDIDATES, validate_settings as validate_split
from shadow_filter import BASELINE, MAX_BYTES, load_candidates, cached_lookup, validate_evidence
from signal_quality import MODELS, REGIMES, VERSION

MODE = "offline_strategy_allocation"
PLAN_KEYS = {"allocations", "min_train_complete", "min_holdout_complete", "max_censor_rate",
             "min_retention_fraction", "min_mean_improvement_points", "min_total_improvement_points",
             "correlation_bucket_seconds"}


def validate_plan(p):
    if not isinstance(p, dict) or set(p) != PLAN_KEYS:
        raise ValueError("explicit allocation plan required")
    variants = p["allocations"]
    if not isinstance(variants, dict) or not 1 <= len(variants) <= 12:
        raise ValueError("require 1..12 named allocations")
    seen = set()
    for name, rules in variants.items():
        if (not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", name)
                or name == BASELINE or not isinstance(rules, dict) or not rules or not set(rules) <= MODELS):
            raise ValueError("invalid allocation name or model")
        for regimes in rules.values():
            if regimes is not None and (not isinstance(regimes, list) or not regimes
                    or any(not isinstance(r, str) or r not in REGIMES for r in regimes)
                    or regimes != sorted(set(regimes))):
                raise ValueError("regimes must be unique sorted known values or null")
        signature = json.dumps(rules, sort_keys=True)
        if signature in seen:
            raise ValueError("duplicate allocation")
        seen.add(signature)
    for k in ("min_train_complete", "min_holdout_complete"):
        if type(p[k]) is not int or not 1 <= p[k] <= MAX_CANDIDATES:
            raise ValueError("invalid " + k)
    if not finite(p["max_censor_rate"]) or not 0 <= p["max_censor_rate"] < 1:
        raise ValueError("invalid censor rate")
    if not finite(p["min_retention_fraction"]) or not 0 < p["min_retention_fraction"] <= 1:
        raise ValueError("invalid retention")
    for k in ("min_mean_improvement_points", "min_total_improvement_points"):
        if not finite(p[k]) or p[k] < 0:
            raise ValueError("invalid " + k)
    if type(p["correlation_bucket_seconds"]) is not int or not 1 <= p["correlation_bucket_seconds"] <= 86400:
        raise ValueError("invalid correlation bucket")
    return p


def fold_plan(s, p):
    if not isinstance(s, dict) or set(s) != {"start", "end", "train_seconds", "test_seconds",
            "horizon", "max_gap", "cost_points", "min_evidence_folds"}:
        raise ValueError("explicit rolling windows required")
    for k in ("train_seconds", "test_seconds", "min_evidence_folds"):
        if type(s[k]) is not int or s[k] < 1:
            raise ValueError("invalid " + k)
    a, b = s["start"], s["end"]
    train, test = s["train_seconds"], s["test_seconds"]
    validate_split(dict(start=a, cutoff=a+train, end=b, horizon=s["horizon"], max_gap=s["max_gap"],
                        cost_points=s["cost_points"], min_complete=p["min_train_complete"],
                        max_censor_rate=p["max_censor_rate"]))
    if test <= s["horizon"] + 2*s["max_gap"]:
        raise ValueError("holdout must exceed label horizon")
    n = math.floor((b-a-train)/test)
    if not 2 <= n <= 24 or not 2 <= s["min_evidence_folds"] <= n:
        raise ValueError("require 2..24 holdouts and explicit minimum evidence folds")
    if p["correlation_bucket_seconds"] > train:
        raise ValueError("correlation bucket exceeds development window")
    return [dict(index=i+1, development_start=a+i*test, holdout_start=a+i*test+train,
                 holdout_end=a+i*test+train+test) for i in range(n)]


def gate(c, rules):
    if rules is None:
        return None
    model = c["candidate"]["model"]
    if model not in rules:
        return "excluded_model"
    regimes = rules[model]
    if regimes is None:
        return None
    q = c["quality"]
    if q["status"] != "scored":
        return "unknown_regime"
    return None if q["inputs"]["regime"] in regimes else "excluded_regime"


def assess(candidates, rules, end, lookup):
    """Chronological first admission wins, even when its label is censored.

    Full label horizon embargo avoids exposure reuse based on hindsight. Gates
    run before exposure checks; conflicts describe signals actually blocked.
    """
    rows = []
    active = None
    for c in candidates:
        item = c["candidate"]
        t = c["observed_ts"]
        q = c["quality"]
        regime = q["inputs"]["regime"] if q["status"] == "scored" else "unknown"
        state = "invalid" if item is None else "purged_boundary" if c["label_available_ts"] >= end else gate(c, rules)
        label = None
        if state is None:
            if active is not None and t < active["label_available_ts"]:
                prior = active["candidate"]
                state = "blocked_opposite" if item["side"] != prior["side"] else (
                    "blocked_same_model" if item["model"] == prior["model"] else "blocked_cross_model")
            else:
                active = c
                label = lookup(c)
                state = label["status"]
        rows.append(dict(seq=c["seq"], observed_ts=t, model=item["model"] if item else "unknown",
                         regime=regime, state=state, label=label))
    return rows


def metrics(rows, minimum, p):
    counts = Counter(r["state"] for r in rows)
    complete = [r["label"]["net_points"] for r in rows if r["state"] in COMPLETE]
    n = len(complete)
    attempted = n + counts["censored"]
    rate = counts["censored"]/attempted if attempted else None
    total = math.fsum(complete) if n else None
    return dict(candidates=len(rows), attempted=attempted, complete=n, censored=counts["censored"],
                censor_rate=rate, evidence_minimum_met=n >= minimum and rate is not None and rate <= p["max_censor_rate"],
                total_net_points=total, mean_net_points=total/n if n else None,
                positive=sum(x > 0 for x in complete),
                **{k: counts[k] for k in ("target", "stop", "timeout", "invalid", "purged_boundary",
                    "excluded_model", "excluded_regime", "unknown_regime", "blocked_opposite",
                    "blocked_same_model", "blocked_cross_model")})


def compare(base, selected, p):
    dm = selected["mean_net_points"]-base["mean_net_points"] if selected["complete"] and base["complete"] else None
    dt = selected["total_net_points"]-base["total_net_points"] if selected["complete"] and base["complete"] else None
    retention = selected["attempted"]/base["attempted"] if base["attempted"] else None
    evidence = base["evidence_minimum_met"] and selected["evidence_minimum_met"] and retention is not None and retention >= p["min_retention_fraction"]
    reason = ("baseline_evidence_unavailable" if not base["evidence_minimum_met"] else
              "allocation_evidence_unavailable" if not selected["evidence_minimum_met"] else
              "retention_below_minimum" if retention < p["min_retention_fraction"] else
              "nonpositive_mean" if selected["mean_net_points"] <= 0 else
              "mean_improvement_below_minimum" if dm <= 0 or dm < p["min_mean_improvement_points"] else
              "total_improvement_below_minimum" if dt < p["min_total_improvement_points"] else "eligible")
    return dict(evidence_minimum_met=bool(evidence), reason=reason, retention_fraction=retention,
                mean_delta_points=dm, total_delta_points=dt)


def correlation(rows_by_model, start, end, p):
    """Standalone development-only, paired occupied complete buckets.

    No imputed zero for absent signals, and no bucket containing a censored
    attempted label. These are descriptive signal-return correlations, not
    portfolio correlations or independent samples.
    """
    width = p["correlation_bucket_seconds"]
    buckets = {}
    for model, rows in rows_by_model.items():
        values = defaultdict(list)
        for r in rows:
            i = math.floor((r["observed_ts"]-start)/width)
            if start+(i+1)*width <= end and r["state"] in EVALUATED:
                values[i].append(r)
        buckets[model] = {i: math.fsum(r["label"]["net_points"] for r in rs)
                          for i, rs in values.items() if all(r["state"] in COMPLETE for r in rs)}
    result = []
    for a, b in combinations(sorted(buckets), 2):
        common = sorted(buckets[a].keys() & buckets[b].keys())
        x = [buckets[a][i] for i in common]
        y = [buckets[b][i] for i in common]
        value = None
        if len(common) >= 3:
            try:
                value = pearson(x, y)
            except (ValueError, ArithmeticError):
                pass
            # statistics.StatisticsError subclasses ValueError.
        result.append(dict(model_a=a, model_b=b, paired_buckets=len(common),
                           pearson=value if value is not None and finite(value) else None))
    return result


def evaluate(candidates, s, p, lookup, progress=None):
    planned = fold_plan(s, p)
    times = [c["observed_ts"] for c in candidates]
    grid = {BASELINE: None, **p["allocations"]}
    folds, pooled_base, pooled_selected = [], [], []
    for f in planned:
        a, b, end = (f[k] for k in ("development_start", "holdout_start", "holdout_end"))
        x, y, z = (bisect_left(times, t) for t in (a, b, end))
        dev, hold = candidates[x:y], candidates[y:z]
        if progress:
            progress(f"Allocation fold {f['index']}/{len(planned)}")
        development = {k: metrics(assess(dev, rules, b, lookup), p["min_train_complete"], p)
                       for k, rules in grid.items()}
        diagnostics = {k: compare(development[BASELINE], m, p) for k, m in development.items() if k != BASELINE}
        eligible = [k for k, d in diagnostics.items() if d["reason"] == "eligible"]
        selected = min(eligible, key=lambda k: (-development[k]["mean_net_points"], -development[k]["total_net_points"], k)) if eligible else BASELINE
        standalone = {m: assess(dev, {m: None}, b, lookup) for m in sorted(MODELS)}
        corr = correlation(standalone, a, b, p)
        # Only the frozen allocation and baseline may request holdout labels.
        br = assess(hold, None, end, lookup)
        sr = assess(hold, grid[selected], end, lookup) if selected != BASELINE else br
        bm, sm = (metrics(rows, p["min_holdout_complete"], p) for rows in (br, sr))
        comparison = compare(bm, sm, p)
        comparison["deterioration_warning"] = selected != BASELINE and comparison["reason"] != "eligible"
        folds.append(dict(f, development=development, development_diagnostics=diagnostics,
                          development_standalone={k: metrics(v, p["min_train_complete"], p) for k,v in standalone.items()},
                          development_correlations=corr, selected=selected,
                          selection_reason="development_only_improvement" if eligible else "no_qualifying_allocation",
                          holdout_baseline=bm, holdout_selected=sm, holdout_comparison=comparison))
        pooled_base.extend(br)
        pooled_selected.extend(sr)
    def pair(br, sr):
        return dict(baseline=metrics(br, p["min_holdout_complete"], p), selected=metrics(sr, p["min_holdout_complete"], p))
    groups = {}
    for key in ("model", "regime"):
        groups[key] = {k: pair([r for r in pooled_base if r[key]==k], [r for r in pooled_selected if r[key]==k])
                       for k in sorted({r[key] for r in pooled_base})}
    n = sum(f["holdout_comparison"]["evidence_minimum_met"] for f in folds)
    changed = [f for f in folds if f["selected"] != BASELINE]
    qualified = [f for f in changed if f["holdout_comparison"]["evidence_minimum_met"]]
    return dict(folds=folds, summary=dict(planned_folds=len(folds), evidence_folds=n,
                minimum_evidence_folds_met=n>=s["min_evidence_folds"], selected_allocation_folds=len(changed),
                allocation_evidence_folds=len(qualified), minimum_allocation_evidence_folds_met=len(qualified)>=s["min_evidence_folds"],
                deterioration_folds=sum(f["holdout_comparison"]["deterioration_warning"] for f in changed),
                selection_counts={k: sum(f["selected"]==k for f in folds) for k in grid},
                unused_tail_candidates=len(candidates)-bisect_left(times, planned[-1]["holdout_end"]),
                pooled_holdout=pair(pooled_base, pooled_selected), holdout_groups=groups))


def run(path, symbol, settings, plan, progress=None):
    p = validate_plan(plan)
    fold_plan(settings, p)
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("invalid symbol")
    cache = {}
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True, timeout=5)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("database integrity failed")
        candidates, prefix, duplicates = load_candidates(db, symbol, settings)
        evaluation = evaluate(candidates, settings, p, cached_lookup(db, symbol, settings, cache), progress)
    return dict(schema_version=1, mode=MODE, symbol=symbol, score_version=VERSION, settings=settings, plan=p,
                through_seq=prefix, duplicate_records=duplicates, candidates=candidates,
                labels=[cache[k] for k in sorted(cache)], evaluation=evaluation,
                execution_enabled=False, live_probability=None, live_trading_ready=False, completeness_verified=False)


def read_report(path, symbol):
    unavailable = dict(status="unavailable", execution_enabled=False)
    if path is None:
        return dict(unavailable, status="not_configured")
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return dict(unavailable, status="missing")
    try:
        r = read_object(path, max_bytes=MAX_BYTES)
        flag_contract(r, MODE, symbol)
        p, s = validate_plan(r["plan"]), r["settings"]
        fold_plan(s, p)
        cache = validate_evidence(r, s)
        requested = set()
        def lookup(c):
            requested.add(c["seq"])
            return cache[c["seq"]]
        e = evaluate(r["candidates"], s, p, lookup)
        if requested != set(cache) or e != r["evaluation"]:
            raise ValueError("evaluation mismatch")
        return dict(status="ready", settings=s, plan=p, evaluation=e, score_version=VERSION,
                    through_seq=r["through_seq"], duplicate_records=r["duplicate_records"], execution_enabled=False)
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, OSError):
        return unavailable


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--config")
    src.add_argument("--db")
    parser.add_argument("--symbol", default="XAUTUSD")
    parser.add_argument("--plan", required=True)
    parser.add_argument("--out")
    for k in ("start", "end", "cost-points"):
        parser.add_argument("--"+k, required=True, type=float)
    for k in ("train-seconds", "test-seconds"):
        parser.add_argument("--"+k, required=True, type=int)
    parser.add_argument("--horizon", type=float, default=3600)
    parser.add_argument("--max-gap", type=float, default=5)
    parser.add_argument("--min-evidence-folds", type=int, default=2)
    a = parser.parse_args()
    try:
        p = json.loads(Path(a.plan).read_text())
        if a.config:
            from automation_config import load
            cfg = load(a.config)
            if a.symbol != "XAUTUSD":
                raise ValueError("config supplies symbol")
            path, symbol = cfg["recording"]["db"], cfg["symbol"]
            out = Path(a.out) if a.out else cfg["work_dir"]/"strategy-allocation.json"
        else:
            if not a.out:
                raise ValueError("--db requires --out")
            path, symbol, out = a.db, a.symbol, Path(a.out)
        if out.exists() or out.is_symlink():
            raise ValueError("choose a new output path")
        s = {k: getattr(a, k) for k in ("start", "end", "train_seconds", "test_seconds", "horizon",
                                      "max_gap", "cost_points", "min_evidence_folds")}
        import sys
        r = run(path, symbol, s, p, progress=lambda m: print(m, file=sys.stderr, flush=True))
        raw = json.dumps(r, allow_nan=False, separators=(",", ":"))
        if len(raw.encode()) > MAX_BYTES:
            raise ValueError("report exceeds size cap")
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=out.parent, delete=False) as f:
            temp = Path(f.name)
            try:
                f.write(raw)
            except BaseException:
                f.close()
                temp.unlink(missing_ok=True)
                raise
        try:
            os.link(temp, out)
        finally:
            temp.unlink(missing_ok=True)
        print(json.dumps(r["evaluation"]["summary"]))
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, sqlite3.Error) as e:
        parser.error(str(e))


if __name__ == "__main__":
    main()
