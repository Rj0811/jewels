"""Offline fixed-scenario portfolio risk simulation; no fills or execution."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_FLOOR
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from production_status import finite, flag_contract, read_object
from quality_validation import COMPLETE, MAX_CANDIDATES
from shadow_filter import MAX_BYTES, cached_lookup, load_candidates, validate_evidence
from signal_quality import MODELS, REGIMES, VERSION
from strategy_allocation import gate

MODE = "offline_portfolio_risk"
IST = timezone(timedelta(hours=5, minutes=30))
PLAN_KEYS = {"initial_equity", "point_value", "quantity_step", "min_quantity", "max_quantity",
             "rules", "min_complete", "scenarios"}
LIMIT_KEYS = {"risk_fraction", "daily_loss_fraction", "drawdown_fraction", "max_notional_fraction",
              "max_trades_per_day", "max_consecutive_losses_per_day"}


def dec(x):
    return Decimal(str(x))


def validate_plan(p):
    if not isinstance(p, dict) or set(p) != PLAN_KEYS:
        raise ValueError("explicit portfolio plan required")
    for k in ("initial_equity", "point_value", "quantity_step", "min_quantity", "max_quantity"):
        if not finite(p[k]) or not 1e-12 <= p[k] <= 1e12:
            raise ValueError("invalid " + k)
    if (p["min_quantity"] > p["max_quantity"] or any(dec(p[k]) % dec(p["quantity_step"])
            for k in ("min_quantity", "max_quantity"))):
        raise ValueError("quantity limits must be step aligned")
    if type(p["min_complete"]) != int or not 1 <= p["min_complete"] <= MAX_CANDIDATES:
        raise ValueError("invalid minimum complete count")
    rules = p["rules"]
    if rules is not None:
        if not isinstance(rules, dict) or not rules or not set(rules) <= MODELS:
            raise ValueError("invalid model rules")
        for regimes in rules.values():
            if regimes is not None and (not isinstance(regimes, list) or not regimes
                    or any(not isinstance(v, str) or v not in REGIMES for v in regimes)
                    or regimes != sorted(set(regimes))):
                raise ValueError("invalid regime allowlist")
    scenarios = p["scenarios"]
    if not isinstance(scenarios, dict) or not 1 <= len(scenarios) <= 8:
        raise ValueError("require 1..8 named fixed scenarios")
    for name, limits in scenarios.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", name):
            raise ValueError("invalid scenario name")
        if not isinstance(limits, dict) or set(limits) != LIMIT_KEYS:
            raise ValueError("explicit risk limits required")
        for k in ("risk_fraction", "daily_loss_fraction", "drawdown_fraction", "max_notional_fraction"):
            if not finite(limits[k]) or not 0 < limits[k] <= 1:
                raise ValueError("invalid " + k)
        if not limits["risk_fraction"] <= min(limits["daily_loss_fraction"], limits["drawdown_fraction"]):
            raise ValueError("risk exceeds loss or drawdown limit")
        for k in ("max_trades_per_day", "max_consecutive_losses_per_day"):
            if type(limits[k]) != int or not 1 <= limits[k] <= MAX_CANDIDATES:
                raise ValueError("invalid " + k)
    return p


def validate_settings(s):
    if not isinstance(s, dict) or set(s) != {"start", "end", "cost_points", "horizon", "max_gap"}:
        raise ValueError("explicit window required")
    if (not all(finite(v) for v in s.values()) or not 0 < s["start"] < s["end"] <= 253402214400
            or s["end"]-s["start"] > 31*86400 or not 0 < s["horizon"] <= 3600
            or not 0 < s["max_gap"] <= 5 or not 0 <= s["cost_points"] <= 1e6
            or s["end"]-s["start"] <= s["horizon"]+2*s["max_gap"]):
        raise ValueError("invalid window, horizon, cost or gap")
    return s


def day(t):
    return datetime.fromtimestamp(t, IST).date().isoformat()


def size(c, equity, day_start, peak, s, p, limits):
    """Size from recorded reference stop and linear point value, never future quote."""
    unit_risk = (abs(dec(c["entry_reference"])-dec(c["stop_reference"]))+dec(s["cost_points"]))*dec(p["point_value"])
    unit_notional = dec(c["entry_reference"])*dec(p["point_value"])
    daily_remaining = day_start*dec(limits["daily_loss_fraction"])+min(Decimal(0), equity-day_start)
    drawdown_remaining = equity-peak*(1-dec(limits["drawdown_fraction"]))
    budget = min(equity*dec(limits["risk_fraction"]), daily_remaining, drawdown_remaining)
    notional_budget = equity*dec(limits["max_notional_fraction"])
    if min(budget, unit_risk, unit_notional, notional_budget) <= 0:
        return None
    step = dec(p["quantity_step"])
    quantity = (min(budget/unit_risk, notional_budget/unit_notional, dec(p["max_quantity"]))/step).to_integral_value(rounding=ROUND_FLOOR)*step
    if quantity < dec(p["min_quantity"]) or quantity*unit_risk > budget or quantity*unit_notional > notional_budget:
        return None
    return quantity, quantity*unit_risk, quantity*unit_notional


def simulate(candidates, s, p, limits, lookup):
    """Realize outcomes at label availability; no early release or hindsight sizing."""
    initial = equity = peak = dec(p["initial_equity"])
    max_dd = Decimal(0)
    max_dd_fraction = Decimal(0)
    current = None
    day_start = equity
    trades = streak = max_streak = 0
    active = None
    halted = None
    halt_ts = None
    unresolved = False
    rows, days, curve = [], {}, [dict(ts=s["start"], equity=float(equity))]
    daily_lock = None
    breaches = 0
    daily_breaches = 0
    drawdown_breaches = 0

    def halt(reason, ts):
        nonlocal halted, halt_ts
        if halted is None:
            halted, halt_ts = reason, ts

    def settle():
        nonlocal active, equity, peak, max_dd, max_dd_fraction, streak, max_streak, unresolved, breaches, daily_lock, daily_breaches, drawdown_breaches
        if active is None:
            return
        c, row, qty, risk = active
        label = lookup(c)
        ts = c["label_available_ts"]
        row["state"] = label["status"]
        if label["status"] == "censored":
            unresolved = True
            days[current]["censored"] += 1
            halt("unresolved_outcome", ts)
        elif label["status"] in COMPLETE:
            net = dec(label["net_points"])*qty*dec(p["point_value"])
            equity += net
            peak = max(peak, equity)
            dd = peak-equity
            max_dd = max(max_dd, dd)
            max_dd_fraction = max(max_dd_fraction, dd/peak)
            streak = streak+1 if net < 0 else 0
            max_streak = max(max_streak, streak)
            breach = -net > risk
            breaches += breach
            row.update(net_units=float(net), realized_r=float(net/risk), settled_ts=ts,
                       exit_ts=label["exit_ts"], equity_after=float(equity), risk_overrun=breach)
            days[current]["complete"] += 1
            days[current]["net_units"] = float(equity-day_start)
            days[current]["last_known_equity"] = float(equity)
            curve.append(dict(ts=ts, equity=float(equity)))
            if equity-day_start <= -day_start*dec(limits["daily_loss_fraction"]):
                daily_lock = "daily_loss_limit"
                daily_breaches += equity-day_start < -day_start*dec(limits["daily_loss_fraction"])
            if dd >= peak*dec(limits["drawdown_fraction"]):
                drawdown_breaches += dd > peak*dec(limits["drawdown_fraction"])
                halt("drawdown_limit", ts)
            if equity <= 0:
                halt("equity_depleted", ts)
        else:
            raise ValueError("invalid outcome")
        active = None

    for c in candidates:
        t, deadline = c["observed_ts"], c["label_available_ts"]
        if active is not None and t >= active[0]["label_available_ts"]:
            settle()
        d = day(t)
        if current != d:
            if active is not None:
                raise ValueError("cross-day exposure invariant")
            current, day_start = d, equity
            trades = streak = 0
            daily_lock = None
            days[d] = dict(day=d, start_known_equity=None if unresolved else float(equity),
                           last_known_equity=None if unresolved else float(equity),
                           admitted=0, complete=0, censored=0, net_units=None)
        item = c["candidate"]
        row = dict(seq=c["seq"], observed_ts=t, model=item["model"] if item else "unknown",
                   side=item["side"] if item else None, day=d, state=None, quantity=None, risk_units=None,
                   reference_notional=None, net_units=None, realized_r=None, settled_ts=None, exit_ts=None,
                   equity_after=None, risk_overrun=False)
        rows.append(row)
        reason = ("invalid" if item is None else "purged_boundary" if deadline >= s["end"] else
                  "purged_day_boundary" if day(deadline) != d else gate(c, p["rules"]))
        if reason is None:
            if halted:
                reason = "portfolio_halted"
            elif active is not None:
                reason = "blocked_opposite" if item["side"] != active[0]["candidate"]["side"] else "blocked_same_side"
            elif daily_lock:
                reason = daily_lock
            elif trades >= limits["max_trades_per_day"]:
                reason = "daily_trade_limit"
            elif streak >= limits["max_consecutive_losses_per_day"]:
                reason = "daily_loss_streak_limit"
            else:
                sized = size(item, equity, day_start, peak, s, p, limits)
                if sized is None:
                    reason = "insufficient_size_budget"
                else:
                    qty, risk, notional = sized
                    row.update(quantity=float(qty), risk_units=float(risk), reference_notional=float(notional))
                    active = (c, row, qty, risk)
                    trades += 1
                    days[d]["admitted"] += 1
        row["state"] = reason
    settle()
    counts = Counter(r["state"] for r in rows)
    closed = [r for r in rows if r["state"] in COMPLETE]
    net = [r["net_units"] for r in closed]
    gains = math.fsum(v for v in net if v > 0)
    losses = -math.fsum(v for v in net if v < 0)
    n = len(closed)
    def totals(group):
        return dict(admitted=sum(r["quantity"] is not None for r in group),
                    complete=sum(r["state"] in COMPLETE for r in group),
                    censored=sum(r["state"]=="censored" for r in group),
                    realized_net_units=math.fsum(r["net_units"] for r in group if r["state"] in COMPLETE)
                    if any(r["state"] in COMPLETE for r in group) else None)
    by_model = defaultdict(list)
    for row in rows:
        by_model[row["model"]].append(row)
    # A censored position makes final equity and interval return unknown.
    bounded_return = float((equity-initial)/initial) if not unresolved and n else None
    return dict(metrics=dict(candidates=len(rows), admitted=n+counts["censored"], complete=n,
                censored=counts["censored"], minimum_complete_met=n>=p["min_complete"],
                outcome_chain_resolved=not unresolved, evidence_minimum_met=n>=p["min_complete"] and not unresolved,
                initial_equity=float(initial), last_known_equity=float(equity), final_equity=None if unresolved else float(equity),
                realized_net_units=float(equity-initial) if n else None, return_fraction=bounded_return,
                max_closed_drawdown_units=float(max_dd), max_closed_drawdown_fraction=float(max_dd_fraction),
                return_to_closed_drawdown=bounded_return/float(max_dd_fraction) if bounded_return is not None and max_dd_fraction else None,
                mean_realized_r=math.fsum(r["realized_r"] for r in closed)/n if n else None,
                profit_factor=gains/losses if losses else None, max_daily_loss_streak=max_streak,
                risk_overruns=breaches, daily_loss_overruns=daily_breaches, drawdown_overruns=drawdown_breaches,
                halt_reason=halted, halt_ts=halt_ts, decision_counts=dict(sorted(counts.items()))),
                days=list(days.values()), equity_curve=curve, models={m:totals(rs) for m,rs in sorted(by_model.items())},
                decisions=rows)


def evaluate(candidates, s, p, lookup, progress=None):
    result = {}
    for name, limits in p["scenarios"].items():
        if progress:
            progress("Portfolio scenario " + name)
        result[name] = simulate(candidates, s, p, limits, lookup)
    return dict(scenarios=result)


def run(path, symbol, settings, plan, progress=None):
    s, p = validate_settings(settings), validate_plan(plan)
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("invalid symbol")
    cache = {}
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True, timeout=5)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("database integrity failed")
        candidates, prefix, duplicates = load_candidates(db, symbol, s)
        evaluation = evaluate(candidates, s, p, cached_lookup(db, symbol, s, cache), progress)
    return dict(schema_version=1, mode=MODE, symbol=symbol, score_version=VERSION, settings=s, plan=p,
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
        p, s = validate_plan(r["plan"]), validate_settings(r["settings"])
        cache = validate_evidence(r, s)
        requested = set()
        def lookup(c):
            requested.add(c["seq"])
            return cache[c["seq"]]
        e = evaluate(r["candidates"], s, p, lookup)
        if requested != set(cache) or e != r["evaluation"]:
            raise ValueError("evaluation mismatch")
        # Detailed per-candidate decisions stay in saved artifact, not polling API.
        projection = {k:{a:b for a,b in v.items() if a!="decisions"} for k,v in e["scenarios"].items()}
        return dict(status="ready", settings=s, plan=p, evaluation=dict(scenarios=projection),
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
    parser.add_argument("--horizon", type=float, default=3600)
    parser.add_argument("--max-gap", type=float, default=5)
    a = parser.parse_args()
    try:
        p = json.loads(Path(a.plan).read_text())
        if a.config:
            from automation_config import load
            cfg = load(a.config)
            if a.symbol != "XAUTUSD":
                raise ValueError("config supplies symbol")
            path, symbol = cfg["recording"]["db"], cfg["symbol"]
            out = Path(a.out) if a.out else cfg["work_dir"]/"portfolio-risk.json"
        else:
            if not a.out:
                raise ValueError("--db requires --out")
            path, symbol, out = a.db, a.symbol, Path(a.out)
        if out.exists() or out.is_symlink():
            raise ValueError("choose a new output path")
        s = {k:getattr(a,k) for k in ("start","end","cost_points","horizon","max_gap")}
        import sys
        r = run(path,symbol,s,p,progress=lambda m:print(m,file=sys.stderr,flush=True))
        raw = json.dumps(r,allow_nan=False,separators=(",",":"))
        if len(raw.encode()) > MAX_BYTES:
            raise ValueError("report exceeds size cap")
        with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=out.parent,delete=False) as f:
            temp = Path(f.name)
            try:
                f.write(raw)
            except BaseException:
                f.close()
                temp.unlink(missing_ok=True)
                raise
        try:
            os.link(temp,out)
        finally:
            temp.unlink(missing_ok=True)
        print(json.dumps({k:v["metrics"] for k,v in r["evaluation"]["scenarios"].items()}))
    except (OSError,ValueError,TypeError,KeyError,ArithmeticError,sqlite3.Error) as e:
        parser.error(str(e))


if __name__ == "__main__":
    main()
