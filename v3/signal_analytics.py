"""Daily descriptive analytics for persisted candidates, independent of paper mode."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import sqlite3
from statistics import mean
import time

from statistics_engine import replay
from signal_quality import recorded

IST = timezone(timedelta(hours=5, minutes=30))
HORIZON = 3600
MAX_GAP = 5
MAX_CANDIDATES = 500
COMPLETE = {"target", "stop", "timeout"}


def _key(p):
    return (p["model"], p["side"], p["trigger_ts"])


def _quote(kind, ts, p):
    try:
        if kind == "quote":
            bid, ask = float(p["bid"]), float(p["ask"])
        else:
            bid = max(float(v["price"]) for v in p["buy"] if float(v["size"]) > 0)
            ask = min(float(v["price"]) for v in p["sell"] if float(v["size"]) > 0)
        if not all(math.isfinite(x) for x in (bid, ask)) or not 0 < bid <= ask:
            raise ValueError("invalid book")
        return dict(ts=ts, bid=bid, ask=ask)
    except (KeyError, TypeError, ValueError, OverflowError):
        return dict(ts=ts, bid=0, ask=0)


def _outcome(db, symbol, seq, received, p, now, cost):
    # Evaluation begins only AFTER the recorded candidate, never at its
    # potentially earlier trigger/snapshot timestamp. Distances are rebased
    # onto the first subsequent observed quote by the existing replay engine.
    last = received
    diagnostic = None
    issue_ts = None
    gap = None
    entered = None

    def quotes():
        nonlocal last, diagnostic, issue_ts, gap, entered
        events = db.execute(
            "SELECT kind,observed_ts,payload FROM events WHERE symbol=? "
            "AND seq>? AND kind IN ('book','quote','feed_reset') ORDER BY seq",
            (symbol, seq))
        for kind, ts, raw in events:
            if ts > min(now, received + HORIZON + 2*MAX_GAP):
                break
            q = _quote(kind, ts, json.loads(raw)) if kind != "feed_reset" else dict(ts=ts,bid=0,ask=0)
            if kind == "feed_reset":
                diagnostic = "feed_reset"
            elif ts == received and entered is None:
                # Engine skips same-receipt quotes; same-receipt resets are
                # handled explicitly below instead of silently skipped.
                continue
            elif ts <= last:
                diagnostic = "non_increasing_quote_time"
            elif ts-last > MAX_GAP:
                diagnostic = "quote_gap"
            elif not q["bid"]:
                diagnostic = "invalid_quote"
            if diagnostic:
                issue_ts, gap = ts, ts-last
                return
            if entered is None:
                entered = ts
            last = ts
            yield q

    result = replay(dict(p, observed_ts=received), quotes(), horizon=HORIZON,
                    cost_points=cost, max_gap=MAX_GAP)
    if result["status"] == "censored":
        if diagnostic is None:
            if now-last <= MAX_GAP and now < (entered or received)+HORIZON:
                result["status"] = "pending"
                diagnostic = "awaiting_forward_quotes"
            else:
                diagnostic = "insufficient_forward_quotes"
        result["reason"] = diagnostic
    else:
        result["reason"] = None
    result.update(entry_ts=entered, last_quote_ts=last if entered is not None else None,
                  issue_ts=issue_ts, gap_seconds=gap,
                  elapsed_seconds=result["exit_ts"]-entered if result["exit_ts"] is not None else None,
                  # Partial excursions on censored/pending observations are not full outcomes.
                  excursion_complete=result["status"] in COMPLETE)
    return result


def _summary(rows):
    counts = Counter(r["status"] for r in rows)
    complete = [r for r in rows if r["status"] in COMPLETE]
    n = len(complete)
    return dict(total=len(rows), buys=sum(r["side"]=="BUY" for r in rows),
                sells=sum(r["side"]=="SELL" for r in rows), complete=n,
                targets=counts["target"], stops=counts["stop"], timeouts=counts["timeout"],
                censored=counts["censored"], pending=counts["pending"],
                invalid=counts["invalid"], observed_target_rate=counts["target"]/n if n else None,
                mean_net_points=mean(r["net_points"] for r in complete) if n else None,
                mean_gross_points=mean(r["gross_points"] for r in complete) if n else None,
                mean_mfe=mean(r["mfe"] for r in complete) if n else None,
                mean_mae=mean(r["mae"] for r in complete) if n else None,
                mean_realized_r=mean(r["net_points"]/r["risk_points"] for r in complete) if n else None)


def analyze(path, symbol, day=None, *, cost_points=0.0, now=None):
    now = time.time() if now is None else now
    if not math.isfinite(now) or now<=0 or not math.isfinite(cost_points) or cost_points<0:
        raise ValueError("invalid analytics settings")
    today = datetime.fromtimestamp(now, IST).date()
    day = today if day is None else date.fromisoformat(day)
    if day > today:
        raise ValueError("future date")
    start = datetime.combine(day, datetime.min.time(), IST).timestamp()
    end = start + 86400
    uri = Path(path).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
        db.execute("BEGIN")
        events = db.execute(
            "SELECT seq,observed_ts,payload FROM events WHERE symbol=? "
            "AND kind='candidate' AND observed_ts>=? AND observed_ts<? AND observed_ts<=? "
            "ORDER BY seq LIMIT ?", (symbol,start,end,now,MAX_CANDIDATES+1)).fetchall()
        if len(events)>MAX_CANDIDATES:
            raise ValueError("daily candidate limit exceeded")
        reasons, failed, checked = Counter(), Counter(), Counter()
        snapshots = candidate_snapshots = rejected = 0
        contexts = {}
        for ts, raw in db.execute(
            "SELECT observed_ts,payload FROM events WHERE symbol=? AND kind='intelligence' "
            "AND observed_ts>=? AND observed_ts<? AND observed_ts<=? ORDER BY seq",
            (symbol,start,end,now)):
            p = json.loads(raw)
            snapshots += 1
            facts = p.get("facts") or {}
            candidate = p.get("candidate")
            if candidate:
                candidate_snapshots += 1
                try:
                    contexts.setdefault((_key(candidate),ts), facts)
                except (KeyError, TypeError):
                    pass
            else:
                rejected += 1
                for reason in set(str(r) for r in (p.get("reasons") or ["unspecified"])):
                    reasons[reason] += 1
            for key,value in (facts.get("readiness") or {}).items():
                if type(value) is bool:
                    checked[key]+=1
                    failed[key]+=int(not value)
        rows, seen = [], set()
        duplicates = 0
        for seq, ts, raw in events:
            p = json.loads(raw)
            row = dict(seq=seq, recorded_ts=ts, observed_ts=p.get("observed_ts"),
                       model=p.get("model"), side=p.get("side"), trigger_ts=p.get("trigger_ts"),
                       entry_reference=p.get("entry_reference"), stop_reference=p.get("stop_reference"),
                       target_reference=p.get("target_reference"), executable=False)
            try:
                key = _key(p)
                if key in seen:
                    duplicates += 1
                    continue
                seen.add(key)
                if (not isinstance(p["model"],str) or not p["model"] or
                    not math.isfinite(p["trigger_ts"]) or not 0<p["trigger_ts"]<=ts or
                    not math.isfinite(p["observed_ts"]) or not 0<p["observed_ts"]<=ts or
                    not all(math.isfinite(p[k]) and p[k]>0 for k in
                            ("entry_reference","stop_reference","target_reference"))):
                    raise ValueError("invalid candidate")
                row["risk_points"] = abs(p["stop_reference"]-p["entry_reference"])
                row.update(_outcome(db,symbol,seq,ts,p,now,cost_points))
                row["signal_quality"]=recorded(db,symbol,seq,ts,p)
                context = contexts.get((key,ts), {})
                row["context"] = {k:context[k] for k in
                                  ("regime","volatility","structure_bias","delta_60s","depth_imbalance",
                                   "absorption_candidate","intelligence_context") if k in context}
            except (KeyError, TypeError, ValueError, OverflowError):
                row.update(status="invalid",reason="invalid_candidate",context={})
            rows.append(row)
    models, regimes = defaultdict(list), defaultdict(list)
    for row in rows:
        model = row["model"]
        regime = row["context"].get("regime")
        models[model if isinstance(model,str) and model else "unknown"].append(row)
        regimes[regime if isinstance(regime,str) and regime else "unknown"].append(row)
    return dict(symbol=symbol,date=day.isoformat(),timezone="IST",as_of=now,
                start=start,end=end,horizon_seconds=HORIZON,max_gap_seconds=MAX_GAP,cost_points=cost_points,
                summary=_summary(rows),models={k:_summary(v) for k,v in sorted(models.items())},
                regimes={k:_summary(v) for k,v in sorted(regimes.items())},signals=rows,
                duplicate_records=duplicates,snapshots=snapshots,candidate_snapshots=candidate_snapshots,
                rejected_snapshots=rejected,rejection_reasons=dict(reasons.most_common()),
                readiness={k:dict(checked=n,failed=failed[k]) for k,n in sorted(checked.items())},
                independent_overlapping_observations=True,completeness_verified=False,
                live_probability=None,execution_enabled=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",required=True)
    parser.add_argument("--symbol",default="XAUTUSD")
    parser.add_argument("--date",help="IST calendar date (YYYY-MM-DD); default today")
    parser.add_argument("--cost-points",default=0,type=float)
    args = parser.parse_args()
    print(json.dumps(analyze(args.db,args.symbol,args.date,cost_points=args.cost_points),
                     indent=2,allow_nan=False))


if __name__ == "__main__":
    main()
