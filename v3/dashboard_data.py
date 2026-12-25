"""Pinned read-only dashboard snapshot and explicitly configured report summaries."""
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import time
from auction import profile
from engine import Trade
from paper import recover_paper_state
from forward_supervisor import SESSION_KINDS,session_summary
from performance import summarize_paper
from regime import Bar,classify
from structure import structure

MAX_REPORT_BYTES=64*1024*1024
REPORT_KINDS=("audit","walk_forward","ablation","paper")


def recent(db,symbol,kinds,limit,after=0):
    filters=" AND kind IN ("+",".join("?" for _ in kinds)+")" if kinds else ""
    rows=db.execute("SELECT seq,kind,exchange_ts,observed_ts,payload FROM events "
                    "WHERE symbol=? AND seq>?"+filters+" ORDER BY seq DESC LIMIT ?",
                    (symbol,after,*kinds,limit)).fetchall()
    return [_event(row) for row in reversed(rows)]


def _event(row):
    seq,kind,ts,obs,payload=row
    return dict(seq=seq,kind=kind,exchange_ts=ts,observed_ts=obs,payload=json.loads(payload))


def _age(event,now):
    return now-event["observed_ts"] if event else None


def _fresh(event,now,max_age):
    return bool(event and 0<=now-event["observed_ts"]<=max_age and 0<=now-event["exchange_ts"]<=max_age)


def market_snapshot(path,symbol,tick=None,now=None):
    if tick is not None and (not math.isfinite(tick) or tick<=0):
        raise ValueError("invalid tick")
    now=time.time() if now is None else now
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        db.execute("BEGIN")
        reset=next(iter(recent(db,symbol,("feed_reset",),1)),None)
        cutoff=reset["seq"] if reset else 0
        market=next(iter(recent(db,symbol,("trade","book","quote"),1,cutoff)),None)
        events=recent(db,symbol,("bar",),1000,cutoff)
        candles=[e for e in events if e["payload"]["interval"]==60]
        trades=recent(db,symbol,("trade",),1000,cutoff)
        books=recent(db,symbol,("book",),120,cutoff)
        ai=next(iter(recent(db,symbol,("intelligence",),1,cutoff)),None)
        candidate=next(iter(recent(db,symbol,("candidate",),1,cutoff)),None)
        risk=next(iter(recent(db,symbol,("risk",),1,cutoff)),None)
        book=books[-1] if books else None
        # Historical charts anchor to the last observed market time, not current wall time.
        as_of=max([e["observed_ts"] for e in (market,candles[-1] if candles else None) if e is not None],default=None)
        overlays=None
        if as_of is not None:
            bars=[Bar(e["exchange_ts"],*[float(e["payload"][k]) for k in ("open","high","low","close")]) for e in candles]
            try:
                overlays=dict(regime=classify(bars,as_of),structure=structure(bars,as_of),auction=None,profile_complete=False)
                if tick is not None:
                    samples=[Trade(e["exchange_ts"],float(e["payload"]["price"]),float(e["payload"]["size"]),e["payload"]["side"]) for e in trades]
                    overlays["auction"]=profile(samples,as_of-900,as_of,tick)
            except (ValueError,KeyError,TypeError,OverflowError):
                overlays=None
        try:
            rows=db.execute("SELECT seq,kind,exchange_ts,observed_ts,payload FROM events "
                            "WHERE symbol=? AND kind IN ('paper_entry','paper_exit_pending','paper_partial_exit','paper_management','paper_exit') ORDER BY seq",(symbol,))
            position,closed,_=recover_paper_state(_event(r) for r in rows)
            states=[next(iter(recent(db,symbol,(k,),1)),None) for k in SESSION_KINDS]
            supervisor=session_summary(*states,now)
            paper=dict(available=True,position=position,performance=summarize_paper(closed),
                       recent_exits=closed[-20:],supervisor=supervisor)
        except (ValueError,KeyError,TypeError,OverflowError):
            paper=dict(available=False,error="paper ledger could not be reconciled")
        return dict(symbol=symbol,server_now=now,as_of=as_of,last_reset=reset,
                    market_age_seconds=_age(market,now),book_age_seconds=_age(book,now),
                    market_fresh=_fresh(market,now,5),book_fresh=_fresh(book,now,5),
                    feed_verified=False,execution_enabled=False,live_probability=None,
                    candles=candles[-200:],trades=trades,books=books,overlays=overlays,
                    intelligence=dict(fresh=_fresh(ai,now,15),report=ai["payload"] if _fresh(ai,now,15) else None),
                    candidate=candidate,risk=risk,paper=paper)


METRICS=("total","complete","censored","targets","stops","timeouts","observed_target_rate",
         "mean_net_points","completed_net_points","completed_max_drawdown_points","profit_factor",
         "mean_mfe","mean_mae","sample_minimum_met","observed_snapshot_count")
CAL_METRICS=("attempted","forecasted","abstained","scored","scored_folds","brier_score","log_loss",
             "expected_calibration_error","forecast_coverage","minimum_evidence_met","observed_target_rate",
             "mean_forecast")


def _fields(obj,keys):
    if not isinstance(obj,dict):
        raise ValueError("bad report object")
    return {k:obj.get(k) for k in keys}


def _metrics(obj):
    return _fields(obj,METRICS)


def _audit(a):
    return _fields(a,("symbol","counts","issues","sqlite_ok","basic_quality_check","completeness_verified",
                      "first_observed","last_observed","elapsed_seconds","max_book_gap_seconds","max_trade_age_seconds","reset_markers"))


def _regimes(group):
    if not isinstance(group,dict):
        raise ValueError("bad regime report")
    return {d:{name:_metrics(v) for name,v in group.get(d,{}).items()}
            for d in ("by_regime","by_volatility","by_regime_volatility")}


def _walk(e):
    if e["mode"]!="fixed_policy_walk_forward":
        raise ValueError("unexpected evaluation type")
    o=e["out_of_sample"]
    result=dict(settings=_fields(e,("start","end","train_seconds","test_seconds","horizon","cost_points","min_samples",
                                    "planned_folds","evaluated_folds","sample_minimum_met")),
                overall=_metrics(o["overall"]),models={k:_metrics(v) for k,v in o["models"].items()},
                regimes=_regimes(o.get("regime_performance",{})))
    if "calibration" in e:
        c=e["calibration"]
        result["calibration"]=dict(overall=_fields(c["overall"],CAL_METRICS),
                    models={k:_fields(v,CAL_METRICS) for k,v in c["models"].items()},
                    bins=c["overall"].get("reliability_bins",[]),
                    method=c.get("method"),min_samples=c.get("min_samples"),min_folds=c.get("min_folds"))
    else:
        result["calibration"]=None
    return result


def _summarize(kind,data,symbol):
    if not isinstance(data,dict) or data.get("symbol")!=symbol:
        raise ValueError("report symbol or shape mismatch")
    if data.get("execution_enabled") is not False or data.get("live_probability") is not None:
        raise ValueError("report is not research-only")
    if kind=="audit":
        return dict(status="ready" if data["basic_quality_check"] is True else "blocked",audit=_audit(data))
    result=dict(status="ready" if data["eligible"] is True else "blocked",audit=_audit(data["audit"]))
    if data["audit"].get("symbol")!=symbol:
        raise ValueError("audit symbol mismatch")
    if data["eligible"] is not True:
        result["reason"]=data.get("reason","report did not qualify")
        return result
    if kind=="walk_forward":
        result.update(_walk(data["evaluation"]))
    elif kind=="ablation":
        e=data["evaluation"]
        if e["mode"]!="fixed_policy_baselines_and_ablations":
            raise ValueError("unexpected comparison type")
        result.update(settings=e["common_settings"],evaluated_folds=e["evaluated_folds"],
                       policies={name:dict(description=v["description"],kind=v["kind"],
                                      overall=_metrics(v["evaluation"]["out_of_sample"]["overall"]),
                                      regimes=_regimes(v["evaluation"]["out_of_sample"].get("regime_performance",{})),
                                      versus_full=v.get("versus_full")) for name,v in e["policies"].items()})
        if "rejection_diagnostics" in e:
            from rejection_diagnostics import project
            try:
                diagnostic=project(e["rejection_diagnostics"])
                if diagnostic["evaluated_folds"]!=e["evaluated_folds"]:
                    raise ValueError("diagnostic fold mismatch")
                result["rejection_diagnostics"]=dict(status="ready",**diagnostic)
            except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
                result["rejection_diagnostics"]={"status":"unavailable"}
    elif kind=="paper":
        if data["mode"]!="offline_depth_paper_validation":
            raise ValueError("unexpected paper report type")
        v=data["validation"]
        p=v["performance"]
        result.update(settings=_fields(data,("start","end","target","stop","horizon","entry_latency_seconds","max_book_gap")),
                      validation_complete=v["validation_complete"],sample_minimum_met=v["sample_minimum_met"],
                      counts=v["counts"],risk_denials=v["risk_denials"],halt=v["halt"],
                      open_position=v["open_position"],performance=_fields(p,("closed_trades","net_points","net_account_units",
                          "closed_equity","closed_equity_drawdown_account_units","observed_book_days","observed_days_without_exits",
                          "objective_rate_observed_book_days","daily_observations")))
    return result


def read_reports(paths,symbol):
    result={}
    for kind in REPORT_KINDS:
        filename=paths.get(kind)
        if not filename:
            result[kind]=dict(status="not_configured")
            continue
        try:
            with Path(filename).open("rb") as f:
                raw=f.read(MAX_REPORT_BYTES+1)
            if len(raw)>MAX_REPORT_BYTES:
                raise ValueError("report exceeds size limit")
            def invalid_constant(value):
                raise ValueError("nonfinite JSON")
            data=json.loads(raw,parse_constant=invalid_constant)
            summary=_summarize(kind,data,symbol)
            # Do not let a malformed nonfinite report interrupt other panels.
            json.dumps(summary,allow_nan=False)
            result[kind]=summary
        except (OSError,ValueError,KeyError,TypeError,OverflowError,AttributeError,RecursionError):
            result[kind]=dict(status="unavailable",reason="report missing, malformed, oversized, or incompatible with symbol")
    return dict(symbol=symbol,reports=result,execution_enabled=False,live_probability=None)
