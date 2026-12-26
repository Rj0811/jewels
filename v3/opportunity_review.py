"""Historical discovery and loss review on a pinned, read-only recording journal.

The recorded intelligence receipt is the decision clock. No later acceptance,
candle or quote is used to select a candidate. Outcomes are descriptive only.
"""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict, deque
from contextlib import closing
from datetime import date, datetime
import json
import math
from pathlib import Path
import sqlite3
from statistics import mean
import time

from regime import Bar
from signal_analytics import IST, HORIZON, MAX_GAP, _quote, _outcome
from structure_discovery import VERSION, scan
from structure_analytics import COMPLETE, outcome

MODE = "historical_opportunity_review_v1"
REPORT_FILE = "opportunity-review.json"
MATCH_SECONDS = 300
PURGE_SECONDS = HORIZON + 2 * MAX_GAP
MAX_DAYS = 14
MAX_ROWS = 20000
MIN_COMPLETE = 30


def midnight(day):
    return datetime.combine(date.fromisoformat(day), datetime.min.time(), IST).timestamp()


def valid_candidate(p, ts):
    try:
        return (isinstance(p["model"], str) and bool(p["model"]) and p["side"] in ("BUY","SELL")
                and math.isfinite(p["trigger_ts"]) and 0 < p["trigger_ts"] <= ts
                and math.isfinite(p["observed_ts"]) and 0 < p["observed_ts"] <= ts
                and all(math.isfinite(p[k]) and p[k]>0 for k in ("entry_reference","stop_reference","target_reference"))
                and (p["stop_reference"] < p["entry_reference"] < p["target_reference"] if p["side"]=="BUY"
                     else p["target_reference"] < p["entry_reference"] < p["stop_reference"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def key(p):
    return p["model"],p["side"],p["trigger_ts"]


def context(p):
    facts=p.get("facts")
    if not isinstance(facts,dict):
        return {}
    quality=p.get("signal_quality")
    readiness=facts.get("readiness")
    if not isinstance(readiness,dict):
        readiness={}
    return dict(regime=facts.get("regime","unknown"),volatility=facts.get("volatility","unknown"),
                structure_bias=facts.get("structure_bias","unknown"),
                depth_imbalance=facts.get("depth_imbalance"),delta_60s=facts.get("delta_60s"),
                readiness={k:v for k,v in readiness.items() if type(v) is bool},
                quality_score=quality.get("score") if isinstance(quality,dict) else None)


def quote_at(db,symbol,seq,now,reset_seq,*,tick=None):
    # Bounded time-index lookup, rather than parsing millions of book payloads.
    row=db.execute("SELECT kind,exchange_ts,observed_ts,payload FROM events WHERE symbol=? "
                   "AND observed_ts>=? AND observed_ts<=? AND seq<? AND seq>? "
                   "AND kind IN ('book','quote') ORDER BY seq DESC LIMIT 1",
                   (symbol,now-MAX_GAP,now,seq,reset_seq)).fetchone()
    if row is None:
        return dict(bid=None,ask=None,quote_ts=None)
    kind,ets,obs,raw=row
    payload=json.loads(raw)
    q=_quote(kind,obs,payload)
    result=dict(bid=q["bid"],ask=q["ask"],quote_ts=ets)
    if tick is not None and kind=="book":
        # Same top-ten displayed depth calculation as the live recorder.
        from liquidity import Liquidity
        try:
            book=Liquidity(tick)
            book.ingest(ets,payload["buy"],payload["sell"])
            result["depth_imbalance"]=book.context_imbalance(now,q["bid"],q["ask"],ets)
        except (ValueError,KeyError,TypeError,OverflowError):
            result["depth_imbalance"]=None
    return result


def compare_decision(p,side,now,recent):
    """Describe an exact recorded snapshot, not a causal filter experiment."""
    if "candidate" not in p or (p["candidate"] is not None and not valid_candidate(p["candidate"],now)):
        return "unknown_decision",[],None
    current=p["candidate"]
    if current and current["side"]==side:
        return "same_side_at_snapshot",[],current["model"]
    prior=recent.get(side)
    if prior and 0<=now-prior[0]<=MATCH_SECONDS:
        return "same_side_recent",[],prior[1]
    if current:
        return "opposite_side_at_snapshot",[],current["model"]
    why=p.get("reasons")
    why=list(dict.fromkeys(str(x) for x in why)) if isinstance(why,list) and why else ["unspecified"]
    return "no_candidate_at_snapshot",why,None


def evaluated(db,symbol,row,partition_end,cost):
    # Purge by the maximum outcome window before inspecting future quotes.
    if row["recorded_ts"]+PURGE_SECONDS>=partition_end:
        return dict(row,status="purged_boundary",reason="forward_window_crosses_partition",net_points=None)
    p=row["candidate"]
    fn=outcome if row["source"]=="discovery" else _outcome
    result=fn(db,symbol,row["seq"],row["recorded_ts"],p,partition_end,cost)
    if result.get("mae") is not None:
        result["mae"]=abs(result["mae"])  # original replay uses signed MAE
    if result["status"] in COMPLETE:
        risk=abs((result["entry"] if row["source"]=="discovery" else p["entry_reference"])-p["stop_reference"])
        if result["net_points"]<0:
            if result["net_points"]+cost>=0:
                diagnostic="extra_cost_eroded_nonnegative_gross"
            elif result["status"]=="stop":
                diagnostic="stop_after_1R_favorable" if result["mfe"]>=risk else "stop_before_1R_favorable"
            elif result["status"]=="timeout":
                diagnostic="negative_timeout"
            else:
                diagnostic="negative_completed_outcome"
            result["loss_path"]=diagnostic
    return dict(row,**result)


def metrics(rows):
    counts=Counter(r["status"] for r in rows)
    complete=[r for r in rows if r["status"] in COMPLETE]
    losses=[r for r in complete if r["net_points"]<0]
    profitable=[r for r in complete if r["net_points"]>0]
    return dict(total=len(rows),outcomes=dict(counts),complete=len(complete),profitable=len(profitable),
                losses=len(losses),flat=len(complete)-len(losses)-len(profitable),
                mean_net_points=mean(r["net_points"] for r in complete) if complete else None,
                loss_fraction=len(losses)/len(complete) if complete else None,
                sample_minimum_met=len(complete)>=MIN_COMPLETE)


def group(rows,field):
    groups=defaultdict(list)
    for r in rows:
        groups[str(field(r) or "unknown")].append(r)
    return {k:metrics(v) for k,v in sorted(groups.items())}


def summarize(rows):
    discovery=[r for r in rows if r["source"]=="discovery"]
    original=[r for r in rows if r["source"]=="original"]
    absent=[r for r in discovery if r["comparison"]=="no_candidate_at_snapshot"]
    # Only a known original WAIT with no same-side recent signal qualifies.
    # Overlapping candidates are independent observations, not missed orders.
    reasons=defaultdict(list)
    for r in absent:
        for why in r["original_reasons"]:
            reasons[why].append(r)
    policies={
        "all_discovery":discovery,
        "raid_reversal_only":[r for r in discovery if r["candidate"].get("raid")],
        "net_rr_at_least_3":[r for r in discovery if r["candidate"].get("estimated_net_rr",0)>=3],
        "aligned_5m_and_15m":[r for r in discovery if all(r["candidate"].get("biases",{}).get(tf)==
            ("bullish" if r["candidate"]["side"]=="BUY" else "bearish") for tf in ("5m","15m"))],
    }
    return dict(discovery=metrics(discovery),original=metrics(original),absent_at_decision=metrics(absent),
                later_match_review=group(absent,lambda r:r.get("later_match")),
                policy_comparison={k:metrics(v) for k,v in policies.items()},
                comparison=group(discovery,lambda r:r["comparison"]),
                original_rejection_reasons={k:metrics(v) for k,v in sorted(reasons.items())},
                # Denominator includes wins AND losses in each group.
                loss_groups={src:{"model":group(xs,lambda r:r["candidate"]["model"]),
                    "side":group(xs,lambda r:r["candidate"]["side"]),
                    "regime":group(xs,lambda r:r["context"].get("regime")),
                    "volatility":group(xs,lambda r:r["context"].get("volatility")),
                    "bias":group(xs,lambda r:r["context"].get("structure_bias")),
                    "zone":group(xs,lambda r:r["candidate"].get("zone",{}).get("kind")),
                    "loss_paths":dict(Counter(r["loss_path"] for r in xs if "loss_path" in r))}
                    for src,xs in (("original",original),("discovery",discovery))})


def review(path,symbol,tick,start_date,cutoff_date,end_date,*,cost_points=0.0,max_spread=1.0,now=None):
    now=time.time() if now is None else now
    start,cutoff,end=map(midnight,(start_date,cutoff_date,end_date))
    if not all(math.isfinite(x) for x in (tick,cost_points,max_spread,now)) or tick<=0 or cost_points<0 or max_spread<=0:
        raise ValueError("invalid review settings")
    if not start<cutoff<end<=now or end-start>MAX_DAYS*86400:
        raise ValueError("use ordered IST dates, completed days, maximum 14 days")
    bars={60:deque(maxlen=500),300:deque(maxlen=500)}
    recent={}
    seen_original=set()
    original_by_receipt={}
    rows=[]
    scans=set()
    reasons=Counter()
    counters=Counter()
    reset_seq=0
    segment_ends={}
    last_ts=None
    # A 500 x 5m cache can be reconstructed from at most two days of fresh
    # candles. Any unavailable history remains warm-up; never fill gaps.
    warm=start-2*86400
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
            raise ValueError("journal integrity check failed")
        bound=db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE symbol=?",(symbol,)).fetchone()[0]
        # Restrict comparison clock to actual recorded decision events.
        sql=("SELECT seq,kind,exchange_ts,observed_ts,payload FROM events WHERE symbol=? "
             "AND observed_ts>=? AND observed_ts<? AND seq<=? "
             "AND kind IN ('bar','feed_reset','intelligence','candidate') ORDER BY seq")
        for seq,kind,ets,ts,raw in db.execute(sql,(symbol,warm,end,bound)):
            if not all(math.isfinite(x) and x>0 for x in (ets,ts)) or (last_ts is not None and ts<last_ts):
                raise ValueError("invalid or regressed observation timestamp")
            last_ts=ts
            p=json.loads(raw)
            if not isinstance(p,dict):
                raise ValueError("invalid event payload")
            if kind=="feed_reset":
                for b in bars.values():
                    b.clear()
                recent.clear()
                segment_ends[reset_seq]=ts
                reset_seq=seq
                if ts>=start:
                    counters["resets"]+=1
                continue
            if kind=="bar":
                interval=p["interval"]
                if interval not in bars or ets%interval or ets+interval>ts:
                    raise ValueError("invalid or unclosed recorded candle")
                b=Bar(ets,*[float(p[k]) for k in ("open","high","low","close")])
                if not all(math.isfinite(x) for x in (b.open,b.high,b.low,b.close)) or not 0<b.low<=min(b.open,b.close)<=max(b.open,b.close)<=b.high:
                    raise ValueError("invalid OHLC")
                if bars[interval] and ets<=bars[interval][-1].ts:
                    raise ValueError("unordered recorded candle")
                bars[interval].append(b)
                continue
            if kind=="candidate":
                if not valid_candidate(p,ts):
                    if ts>=start:
                        counters["invalid_original_records"]+=1
                    continue
                k=key(p)
                if k in seen_original:
                    if ts>=start:
                        counters["duplicate_original_records"]+=1
                    continue
                seen_original.add(k)
                recent[p["side"]]=(ts,p["model"])
                if ts>=start:
                    row=dict(source="original",seq=seq,recorded_ts=ts,segment=reset_seq,candidate=dict(p,executable=False),context={})
                    rows.append(row)
                    original_by_receipt[(k,ts)]=row
                continue

            if ts<start:
                continue
            counters["intelligence_snapshots"]+=1
            original=p.get("candidate")
            ctx=context(p)
            if valid_candidate(original,ts):
                match=original_by_receipt.get((key(original),ts))
                if match is not None:
                    match["context"]=ctx
            if not bars[60]:
                counters["snapshots_without_bars"]+=1
                continue
            trigger=bars[60][-1].ts+60
            if not 0<=ts-trigger<60 or trigger in scans:
                continue
            quote=quote_at(db,symbol,seq,ts,reset_seq,tick=tick)
            if (quote["quote_ts"] is None or not 0<=ts-quote["quote_ts"]<=MAX_GAP) and ts-trigger<10:
                continue
            scans.add(trigger)
            r=scan(bars[60],bars[300],ts,**quote,tick=tick,cost_points=cost_points,max_spread=max_spread)
            reasons.update(r["reasons"])
            for candidate in r["candidates"]:
                status,why,model=compare_decision(p,candidate["side"],ts,recent)
                rows.append(dict(source="discovery",seq=seq,recorded_ts=ts,segment=reset_seq,candidate=candidate,
                                 context=ctx,comparison=status,original_reasons=why,original_model=model))
            if len(rows)>MAX_ROWS:
                raise ValueError("review candidate limit exceeded; use a shorter window")
        if len(rows)>MAX_ROWS:
            raise ValueError("review candidate limit exceeded; use a shorter window")
        partitions={}
        for name,lo,hi in (("development",start,cutoff),("holdout",cutoff,end)):
            selected=[evaluated(db,symbol,r,hi,cost_points) for r in rows if lo<=r["recorded_ts"]<hi]
            # Retrospective annotation only. It cannot change the earlier
            # comparison classification, candidate selection or outcome.
            original_times=defaultdict(list)
            for r in selected:
                if r["source"]=="original":
                    original_times[(r["segment"],r["candidate"]["side"])].append(r["recorded_ts"])
            for r in selected:
                if r.get("comparison")!="no_candidate_at_snapshot":
                    continue
                ts=r["recorded_ts"]
                window_end=min(hi,segment_ends.get(r["segment"],hi))
                times=original_times[(r["segment"],r["candidate"]["side"])]
                i=bisect_right(times,ts)
                if i<len(times) and times[i]<=ts+MATCH_SECONDS and times[i]<window_end:
                    r["later_match"]="later_same_side_recorded"
                    r["later_match_delay_seconds"]=times[i]-ts
                elif window_end<=ts+MATCH_SECONDS:
                    r["later_match"]="window_truncated"
                else:
                    r["later_match"]="no_later_same_side_record_in_window"
            partitions[name]=dict(start=lo,end=hi,**summarize(selected),rows=selected)
    counters["closed_bar_scans"]=len(scans)
    return dict(schema_version=1,mode=MODE,status="evaluated" if counters["intelligence_snapshots"] else "no_recorded_decisions",
                symbol=symbol,discovery_version=VERSION,timezone="IST",start_date=start_date,cutoff_date=cutoff_date,
                end_date_exclusive=end_date,source_end_seq=bound,tick=tick,cost_points=cost_points,max_spread=max_spread,
                horizon_seconds=HORIZON,purge_seconds=PURGE_SECONDS,match_seconds=MATCH_SECONDS,
                minimum_complete=MIN_COMPLETE,coverage=dict(counters),scan_reasons=dict(reasons),partitions=partitions,
                independent_overlapping_observations=True,completeness_verified=False,execution_enabled=False,live_probability=None)


def validate_review(r,symbol):
    """Validate the complete artifact without truncating or changing its rows."""
    if (r["schema_version"]!=1 or r["mode"]!=MODE or r["symbol"]!=symbol or r["discovery_version"]!=VERSION or
        r["status"] not in ("evaluated","no_recorded_decisions") or r["execution_enabled"] is not False or
        r["live_probability"] is not None or r["completeness_verified"] is not False or
        r["independent_overlapping_observations"] is not True):
        raise ValueError("incompatible review")
    # Recompute aggregates from rows, rather than trusting report totals.
    start,cutoff,end=map(midnight,(r["start_date"],r["cutoff_date"],r["end_date_exclusive"]))
    if not start<cutoff<end or end-start>MAX_DAYS*86400:
        raise ValueError("invalid review range")
    if set(r["partitions"])!={"development","holdout"}:
        raise ValueError("unexpected review partitions")
    for name,lo,hi in (("development",start,cutoff),("holdout",cutoff,end)):
        part=r["partitions"][name]
        if part["start"]!=lo or part["end"]!=hi:
            raise ValueError("invalid partition boundaries")
        rows=part["rows"]
        if len(rows)>MAX_ROWS or any(x["candidate"].get("executable") is not False or
                x["source"] not in ("original","discovery") or not lo<=x["recorded_ts"]<hi or
                not valid_candidate(x["candidate"],x["recorded_ts"]) or
                x["status"] not in COMPLETE | {"purged_boundary","censored","pending","invalid_entry"} or
                (x["status"] in COMPLETE and not math.isfinite(x["net_points"]))
                for x in rows):
            raise ValueError("invalid review rows")
        expected=summarize(rows)
        if any(part[k]!=v for k,v in expected.items()):
            raise ValueError("inconsistent review")
    json.dumps(r,allow_nan=False)
    return r


def read_report(directory,symbol):
    unavailable=dict(status="unavailable",execution_enabled=False,live_probability=None)
    if directory is None:
        return dict(unavailable,status="not_configured")
    path=Path(directory)/REPORT_FILE
    if not path.exists():
        return dict(unavailable,status="missing")
    try:
        from production_status import read_object
        r=validate_review(read_object(path,max_bytes=64*1024*1024),symbol)
        for part in r["partitions"].values():
            rows=part["rows"]
            # The full rows stay in the saved artifact; bounded dashboard.
            interesting=[x for x in rows if x.get("loss_path") or
                         (x.get("comparison")=="no_candidate_at_snapshot" and
                          x["status"] in COMPLETE and x["net_points"]>0)]
            part["rows"]=interesting[-100:]
            part["displayed_rows"]=len(part["rows"])
            part["interesting_rows"]=len(interesting)
        return r
    except (OSError,ValueError,KeyError,TypeError,OverflowError,AttributeError):
        return unavailable


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--config",help="Existing automation configuration: use recording DB, tick, costs and work directory")
    g.add_argument("--db",help="Recording SQLite journal")
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--tick",type=float)
    p.add_argument("--cost-points",type=float)
    p.add_argument("--start-date",required=True)
    p.add_argument("--cutoff-date",required=True)
    p.add_argument("--end-date",required=True,help="Exclusive IST midnight")
    p.add_argument("--output",help="Report path; defaults to configured work directory with --config")
    a=p.parse_args()
    if a.config:
        if a.tick is not None or a.cost_points is not None:
            p.error("use configured tick and cost with --config")
        from automation_config import load
        c=load(a.config)
        db,symbol,tick,cost=c["recording"]["db"],c["symbol"],c["recording"]["tick"],c["recording"]["cost_points"]
        output=Path(a.output) if a.output else c["work_dir"]/REPORT_FILE
    else:
        if a.tick is None:
            p.error("--db requires --tick")
        db,symbol,tick,cost=a.db,a.symbol,a.tick,a.cost_points if a.cost_points is not None else 0.0
        output=Path(a.output) if a.output else None
    if output is not None and output.resolve() in (Path(db).resolve(),Path(str(db)+"-wal").resolve(),Path(str(db)+"-shm").resolve()):
        p.error("output cannot replace the recording journal")
    try:
        if output is not None and output.exists():
            from production_status import read_object
            if read_object(output,max_bytes=64*1024*1024).get("mode")!=MODE:
                raise ValueError("output already exists and is not an opportunity review")
        r=review(db,symbol,tick,a.start_date,a.cutoff_date,a.end_date,cost_points=cost)
        if output:
            from research_runner import write_json
            output.parent.mkdir(parents=True,exist_ok=True)
            write_json(output,r)
            print(json.dumps(dict(status=r["status"],output=str(output),coverage=r["coverage"],
                                  partitions={k:{x:v[x] for x in ("discovery","original","absent_at_decision")} for k,v in r["partitions"].items()}),indent=2))
        else:
            print(json.dumps(r,indent=2,allow_nan=False))
    except (ValueError,KeyError,TypeError,OSError,sqlite3.Error) as exc:
        p.error(str(exc))


if __name__=="__main__":
    main()
