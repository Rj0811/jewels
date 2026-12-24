"""Deterministic depth-aware paper validation of a pinned historical recording."""
import argparse
from event_calendar import event_risk, load_calendar
from collections import Counter
from contextlib import closing
from dataclasses import asdict
from datetime import datetime,timezone
import json
import math
from pathlib import Path
import sqlite3
from audit import audit_connection
from journal import Journal
from paper import Paper
from pipeline import Pipeline
from risk import Limits
from research_replay import _events
from performance import summarize_paper


def parse_config(config):
    """Explicit simulated account and contract assumptions; no exchange discovery."""
    required={"equity","point_value","quantity_step","min_quantity","max_quantity","cost_per_unit"}
    optional={"limits","linear_fee_rate","slippage_points","exit_latency_seconds","verified_linear_quote_settlement"}
    if not isinstance(config,dict) or not required<=config.keys() or set(config)-required-optional:
        raise ValueError("provide explicit paper account, contract and cost settings")
    kw=dict(config)
    limits=kw.pop("limits",{})
    if not isinstance(limits,dict):
        raise ValueError("invalid limits")
    try:
        limits=Limits(**limits)
    except TypeError as exc:
        raise ValueError("invalid limits") from exc
    verified=kw.pop("verified_linear_quote_settlement",False)
    def number(v):
        return isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v)
    if (not all(number(kw[k]) and kw[k]>0 for k in required-{"cost_per_unit"})
            or not number(kw["cost_per_unit"]) or kw["cost_per_unit"]<0
            or kw["max_quantity"]<kw["min_quantity"]):
        raise ValueError("invalid paper account or contract settings")
    if (not all(number(v) and v>0 for v in (limits.risk_fraction,limits.daily_loss_fraction,
                limits.daily_profit_points,limits.max_spread))
            or not 0<limits.risk_fraction<=limits.daily_loss_fraction<=1
            or not number(limits.cooldown_seconds) or limits.cooldown_seconds<0
            or any(type(v)!=int or v<1 for v in (limits.max_trades,limits.max_consecutive_losses))):
        raise ValueError("invalid paper risk limits")
    fee=kw.get("linear_fee_rate")
    slip=kw.get("slippage_points",0)
    latency=kw.get("exit_latency_seconds",.25)
    if (not number(slip) or slip<0 or not number(latency) or not 0<=latency<5
            or (fee is not None and (verified is not True or not number(fee) or not 0<=fee<1))
            or (fee is None and slip!=0)):
        raise ValueError("invalid cost or latency assumptions; linear settlement must be verified")
    kw.update(limits=limits,exit_latency_seconds=latency,slippage_points=slip)
    return kw


def _day(ts):
    return datetime.fromtimestamp(ts,timezone.utc).date().isoformat()


def _daily(entries,exits,books,initial,objective):
    """Observed UTC days, including zero-exit days; no invented unobserved sessions."""
    days={}
    for day,b in sorted(books.items()):
        days[day]=dict(day=day,book_observations=b["count"],first_book_observed=b["first"],
                       last_book_observed=b["last"],entries=0,closed_trades=0,
                       net_points=0.0,net_account_units=0.0,modeled_cost_account_units=0.0)
    for p in entries:
        days[_day(p["ts"])]["entries"]+=1
    for p in exits:
        d=days[_day(p["exit_ts"])]
        d["closed_trades"]+=1
        d["net_points"]+=p["net_points"]
        d["net_account_units"]+=p["net"]
        d["modeled_cost_account_units"]+=p["realized_cost_per_unit"]*float(p["quantity"])
    equity=peak=initial
    drawdown=0.0
    for p in exits:
        equity+=p["net"]
        peak=max(peak,equity)
        drawdown=max(drawdown,peak-equity)
    running=initial
    for d in days.values():
        running+=d["net_account_units"]
        d.update(closed_equity=running,objective_met=d["net_points"]>=objective)
    return dict(observed_book_days=len(days),observed_days_without_exits=sum(not d["closed_trades"] for d in days.values()),
                observed_objective_days=sum(d["objective_met"] for d in days.values()),
                objective_rate_observed_book_days=(sum(d["objective_met"] for d in days.values())/len(days) if days else None),
                closed_equity=equity,closed_equity_drawdown_account_units=drawdown,
                daily_observations=list(days.values()),
                **summarize_paper(exits,objective))


def simulate(events,symbol,tick,config,*,start,end,target,stop,cadence,entry_latency,max_book_gap,min_closed,execution_book=None,event_calendar=None,exit_policy=None):
    """No stored candidate, fill, risk decision, or balance is used as input."""
    counts=Counter({k:0 for k in ("feed_resets","pending_cancelled_discontinuity","stale_books",
                    "book_gaps","pending_expired","risk_checks","snapshots","unique_candidates",
                    "candidate_skipped_busy","candidate_skipped_no_fresh_depth","queued_entries",
                    "pending_unfilled_at_end")})
    if event_calendar and event_calendar.symbol!=symbol:
        raise ValueError("calendar symbol mismatch")
    deny=Counter()
    books={}
    seen=set()
    pending=None
    last_book=None
    last_snapshot=None
    halt=None
    last_processed=None
    with Journal(":memory:") as ledger:
        if exit_policy is None:
            paper=Paper(ledger,symbol,**config)
        else:
            from position_management import ManagedPaper
            paper=ManagedPaper(ledger,symbol,policy=exit_policy,tick=tick,**config)
        cost=config["cost_per_unit"]/config["point_value"]
        pipeline=Pipeline(symbol,tick,target=target,stop=stop,cost_points=cost,max_spread=config["limits"].max_spread)
        for event in events:
            now=event["observed_ts"]
            if now>=end:
                break
            kind=event["kind"]
            if kind not in ("trade","book","quote","bar","feed_reset"):
                continue
            active=now>=start
            if kind=="feed_reset":
                if active:
                    counts["feed_resets"]+=1
                    if paper.position is not None:
                        halt=dict(reason="feed reset with unresolved position",observed_ts=now,seq=event["seq"])
                        break
                    if pending is not None:
                        counts["pending_cancelled_discontinuity"]+=1
                pending=last_book=last_snapshot=None
            if kind=="book":
                ts=event["exchange_ts"]
                stale=not 0<=now-ts<=5
                gap=last_book is not None and (now-last_book[0]>max_book_gap or ts-last_book[1]>max_book_gap)
                if stale or gap:
                    if active:
                        counts["stale_books" if stale else "book_gaps"]+=1
                        if paper.position is not None:
                            halt=dict(reason="stale book or gap with unresolved position",observed_ts=now,seq=event["seq"])
                            break
                        if pending is not None:
                            counts["pending_cancelled_discontinuity"]+=1
                    pending=last_book=last_snapshot=None
                    pipeline.reset()
                    if stale:
                        continue
            try:
                pipeline.ingest(event)
            except (KeyError,TypeError,ValueError,OverflowError) as exc:
                halt=dict(reason="invalid market replay event",detail=str(exc),observed_ts=now,seq=event["seq"])
                break
            if kind=="book":
                last_book=(now,event["exchange_ts"])
            if not active:
                continue
            last_processed=now
            if pending is not None and now-pending[0]["observed_ts"]>5:
                pending=None
                counts["pending_expired"]+=1
            if kind=="feed_reset":
                continue
            if kind=="book":
                ts=event["exchange_ts"]
                # Optional offline-only adverse book model; the feature pipeline above sees the original event.
                p=execution_book(event["payload"]) if execution_book else event["payload"]
                bid=max(float(x["price"]) for x in p["buy"] if float(x["size"])>0)
                ask=min(float(x["price"]) for x in p["sell"] if float(x["size"])>0)
                q=dict(bid=bid,ask=ask,ts=ts)
                b=books.setdefault(_day(now),dict(count=0,first=now,last=now))
                b["count"]+=1
                b["last"]=now
                if exit_policy is not None and paper.policy.confirmed_swing_at_r:
                    paper.closed_bars=getattr(pipeline,"bars",{}).get(60,())
                paper.quote(q,now,book=p)
                if pending is not None and not event_risk(event_calendar,now)["entry_allowed"]:
                    pending=None
                    counts["calendar_pending_cancelled"]+=1
                if pending is not None:
                    candidate,ready=pending
                    if ts>=ready and ts>candidate["observed_ts"]:
                        pending=None
                        decision=paper.consider(candidate,q,now,book=p)
                        counts["risk_checks"]+=1
                        if not decision["allowed"]:
                            deny[decision["reason"]]+=1
            if last_snapshot is not None and now-last_snapshot<cadence:
                continue
            last_snapshot=now
            snapshot=pipeline.snapshot()
            counts["snapshots"]+=1
            c=snapshot.get("candidate")
            if not c:
                continue
            ident=f'{c["model"]}:{c["side"]}:{c["trigger_ts"]}'
            if ident in seen:
                continue
            seen.add(ident)
            counts["unique_candidates"]+=1
            if not math.isfinite(c["observed_ts"]) or not math.isfinite(c["trigger_ts"]) or c["observed_ts"]!=now or c["trigger_ts"]>now:
                halt=dict(reason="noncausal candidate",observed_ts=now,seq=event["seq"])
                break
            if paper.position is not None or pending is not None:
                counts["candidate_skipped_busy"]+=1
            elif last_book is None or now-last_book[0]>5:
                counts["candidate_skipped_no_fresh_depth"]+=1
            elif not event_risk(event_calendar,now)["entry_allowed"]:
                counts["calendar_candidates_blocked"]+=1
            else:
                candidate=dict(c)
                if exit_policy is not None:
                    candidate["entry_regime"]=snapshot.get("regime",{}).get("regime","unknown")
                pending=(candidate,now+entry_latency)
                counts["queued_entries"]+=1
        events_out=list(ledger.replay(symbol))
        entries=[e["payload"] for e in events_out if e["kind"]=="paper_entry"]
        exits=[e["payload"] for e in events_out if e["kind"]=="paper_exit"]
        counts["entries"]=len(entries)
        counts["closed_positions"]=len(exits)
        counts["partial_exit_events"]=sum(e["kind"]=="paper_partial_exit" for e in events_out)
        if exit_policy is not None:
            counts["scale_out_fill_events"]=sum(l.get("reason")=="scale_out" for p in exits+([paper.position] if paper.position else []) for l in p.get("exit_legs",[]))
        counts["risk_denials"]=sum(deny.values())
        if pending is not None:
            counts["pending_unfilled_at_end"]+=1
        complete=halt is None and paper.position is None and bool(books)
        return dict(validation_complete=complete,halt=halt,last_processed_observed=last_processed,
                    counts=dict(counts),risk_denials=dict(deny),open_position=paper.position,
                    pending_unfilled=pending is not None,entries=entries,closed_positions=exits,
                    performance=_daily(entries,exits,books,config["equity"],config["limits"].daily_profit_points),
                    min_closed=min_closed,sample_minimum_met=complete and len(exits)>=min_closed,
                    execution_enabled=False,live_probability=None,completeness_verified=False)


def run(path,symbol,tick,config,*,start,end,target=10,stop=5,cadence=5,entry_latency=.25,
        max_book_gap=5,min_closed=100,execution_book=None,event_calendar=None,exit_policy=None):
    config=parse_config(config)
    if (not all(math.isfinite(v) for v in (start,end,tick,target,stop,cadence,entry_latency,max_book_gap))
            or not 0<start<end or min(tick,target,stop,cadence,max_book_gap)<=0
            or not 0<=entry_latency<5 or max_book_gap>10 or type(min_closed)!=int or min_closed<1):
        raise ValueError("invalid validation settings")
    cost=config["cost_per_unit"]/config["point_value"]
    if (target-cost)/(stop+cost)<2:
        raise ValueError("target, stop and static cost violate minimum net reward/risk of 2")
    uri=Path(path).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True)) as db:
        db.execute("BEGIN")
        q=audit_connection(db,symbol)
        result=dict(mode="offline_depth_paper_validation",symbol=symbol,eligible=False,audit=q,
                    start=start,end=end,target=target,stop=stop,horizon=3600,cadence=cadence,
                    entry_latency_seconds=entry_latency,max_book_gap=max_book_gap,tick_size=tick,
                    assumptions=dict(config,limits=asdict(config["limits"])),
                    execution_enabled=False,live_probability=None,completeness_verified=False)
        if exit_policy is not None:
            result["exit_policy_id"]=exit_policy.fingerprint(tick)
        if event_calendar is not None:
            if event_calendar.symbol!=symbol:
                raise ValueError("calendar symbol mismatch")
            result["event_calendar_id"]=event_calendar.id
        if not q["sqlite_ok"] or set(q["issues"])-{"unexpected_reset"} or not q["counts"].get("book") or not q["counts"].get("trade"):
            result["reason"]="market audit rejected"
            return result
        if start<q["first_observed"] or end>q["last_observed"]:
            result["reason"]="requested interval not bounded by recording"
            return result
        report=simulate(_events(db,symbol,0,None),symbol,tick,config,start=start,end=end,target=target,
                        stop=stop,cadence=cadence,entry_latency=entry_latency,max_book_gap=max_book_gap,min_closed=min_closed,execution_book=execution_book,event_calendar=event_calendar,exit_policy=exit_policy)
        result.update(eligible=True,validation=report)
        return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True)
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--tick",type=float,required=True)
    p.add_argument("--config",required=True,help="Explicit JSON paper account and contract settings")
    p.add_argument("--start",type=float,required=True)
    p.add_argument("--end",type=float,required=True)
    p.add_argument("--target",type=float,default=10)
    p.add_argument("--stop",type=float,default=5)
    p.add_argument("--cadence",type=float,default=5)
    p.add_argument("--entry-latency",type=float,default=.25)
    p.add_argument("--max-book-gap",type=float,default=5)
    p.add_argument("--min-closed",type=int,default=100)
    p.add_argument("--event-calendar",help="Versioned scheduled event JSON, known at historical evaluation time")
    args=vars(p.parse_args())
    try:
        with open(args.pop("config"),encoding="utf-8") as f:
            config=json.load(f)
        calendar_path=args.pop("event_calendar")
        calendar=load_calendar(calendar_path,args["symbol"]) if calendar_path else None
        result=run(args.pop("db"),config=config,event_calendar=calendar,**args)
    except (ValueError,sqlite3.Error,OSError) as exc:
        p.error(str(exc))
    print(json.dumps(result,indent=2,allow_nan=False))
    raise SystemExit(0 if result.get("validation",{}).get("validation_complete") else 1)


if __name__=="__main__":
    main()
