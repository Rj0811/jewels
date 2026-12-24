"""Read-only paper operations, closed-session comparison and evidence checklist."""
import argparse
from collections import deque
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import time
from forward_supervisor import forward_report_connection
from qualification import (load_bundle,qualify_loaded,check_thresholds,_expected_experiment,number,_json,_bytes)
from recording_readiness import inspect as inspect_recording,_bar,_bar_summary
from performance import closed_metrics
from research_runner import write_json

def check_config(c):
    keys={"recent_seconds","max_book_age_seconds","max_trade_age_seconds","min_comparison_closed",
          "max_expectancy_drop_points","max_target_rate_drop"}
    if not isinstance(c,dict) or set(c)!=keys:
        raise ValueError("explicit monitor window, freshness and degradation thresholds required")
    if (any(not number(c[k]) for k in keys) or not 30<=c["recent_seconds"]<=3600
            or not 0<c["max_book_age_seconds"]<=5 or not 0<c["max_trade_age_seconds"]<=30
            or type(c["min_comparison_closed"])!=int or c["min_comparison_closed"]<1
            or c["max_expectancy_drop_points"]<0 or not 0<=c["max_target_rate_drop"]<=1):
        raise ValueError("invalid monitor configuration")
    return dict(c)

def recent_health(db,symbol,now,c,book_gap=None):
    """Latest reset-separated observations, bounded recent stream diagnostics."""
    reset=db.execute("SELECT seq,observed_ts FROM events WHERE symbol=? AND kind='feed_reset' ORDER BY seq DESC LIMIT 1",(symbol,)).fetchone()
    cutoff=reset[0] if reset else 0
    stream={}
    for kind,age,limit in (("book",min(c["max_book_age_seconds"],book_gap or 5),min(c["max_book_age_seconds"],book_gap or 5)),
                           ("trade",c["max_trade_age_seconds"],c["max_trade_age_seconds"])):
        last=db.execute("SELECT exchange_ts,observed_ts FROM events WHERE symbol=? AND kind=? AND seq>? ORDER BY seq DESC LIMIT 1",
                        (symbol,kind,cutoff)).fetchone()
        prev=None;count=0;stale=0;gaps=0;maxgap=0.
        for ts,obs in db.execute("SELECT exchange_ts,observed_ts FROM events WHERE symbol=? AND kind=? AND seq>? AND observed_ts>=? ORDER BY seq",
                                  (symbol,kind,cutoff,now-c["recent_seconds"])):
            count+=1
            if not 0<=obs-ts<=age or obs>now:
                stale+=1
            if prev is not None:
                g=max(ts-prev[0],obs-prev[1])
                maxgap=max(maxgap,g)
                if g>limit or ts<prev[0] or obs<prev[1] or (kind=="book" and ts==prev[0]):
                    gaps+=1
            prev=(ts,obs)
        stream[kind]=dict(observations=count,last_exchange_ts=last[0] if last else None,
                          last_observed_ts=last[1] if last else None,age_seconds=now-last[1] if last else None,
                          fresh=bool(last and 0<=now-last[0]<=age and 0<=now-last[1]<=age),
                          stale_observations=stale,gaps=gaps,max_gap_seconds=maxgap)
    bars={60:deque(maxlen=500),300:deque(maxlen=500)}
    invalid=0
    # Bounded recent candle history; only received, completed bars after the latest reset.
    rows=db.execute("SELECT exchange_ts,observed_ts,payload FROM events WHERE symbol=? AND kind='bar' AND seq>? ORDER BY seq DESC LIMIT 1000",(symbol,cutoff)).fetchall()
    for ts,obs,raw in reversed(rows):
        try:
            if obs>now:
                raise ValueError("future bar receipt")
            _bar(raw,ts,obs,bars)
        except (ValueError,TypeError,KeyError,OverflowError):
            invalid+=1
    reset_count=db.execute("SELECT COUNT(*) FROM events WHERE symbol=? AND kind='feed_reset' AND observed_ts>=? AND observed_ts<=?",(symbol,now-c["recent_seconds"],now)).fetchone()[0]
    return dict(streams=stream,bars=_bar_summary(bars,now),invalid_recent_bars=invalid,
                latest_reset_at=reset[1] if reset else None,recent_resets=reset_count)

def operations(forward,health,c,now):
    state=forward["supervisor"]["status"]
    active=state in ("observing","awaiting_book","awaiting_heartbeat")
    alerts=[]
    def alert(code,severity,detail):
        alerts.append(dict(code=code,severity=severity,detail=detail))
    q=forward["audit"]
    if not q["sqlite_ok"] or set(q["issues"])-{"unexpected_reset"}:
        alert("journal_integrity","critical","SQLite or non-reset market audit issues")
    if forward["session_integrity_issues"]:
        alert("session_integrity","critical","Supervisor session sequence could not be reconciled")
    if q["last_observed"] is not None and q["last_observed"]>now:
        alert("future_journal_time","critical","Journal observation exceeds monitor clock")
    if state=="halted":
        alert("durable_halt","critical",forward["supervisor"].get("halt_reason") or "Supervisor halted")
    if state=="heartbeat_stale":
        alert("heartbeat_stale","critical","Supervisor heartbeat expired or clock reversed")
    if forward["open_position"] is not None and (not active or not health["streams"]["book"]["fresh"]):
        alert("unresolved_exposure","critical","Open simulated exposure without active fresh-book supervision")
    if active:
        for kind,s in health["streams"].items():
            if not s["fresh"]:
                alert(kind+"_stale","warning",kind+" observations missing or stale in current segment")
            if s["gaps"] or s["stale_observations"]:
                alert(kind+"_continuity","warning",kind+" gaps or stale observations in recent window")
        if health["recent_resets"]:
            alert("recent_reset","warning","Recent reset; no continuity is assumed across it")
        if health["invalid_recent_bars"]:
            alert("invalid_bars","critical","Recent candle payload or ordering invalid")
        if any(not b["fresh_at_recorded_time"] or not b["structure_ready"] for b in health["bars"].values()):
            alert("candle_readiness","warning","Closed candle freshness or structure readiness missing")
        if not health["bars"]["60"].get("regime_ready"):
            alert("regime_warmup","warning","1m regime history not ready")
    if not active and state not in ("halted","heartbeat_stale") and forward["paper_events_outside_confirmed_sessions"]:
        alert("paper_records_outside_session","critical","Paper records outside durably confirmed sessions")
    status="blocked" if any(a["severity"]=="critical" for a in alerts) else "degraded" if alerts else "observing" if state=="observing" else "idle"
    return dict(status=status,supervisor_state=state,alerts=alerts,open_position=forward["open_position"],
                provisional_metrics=forward["qualification_metrics"],paper_records_outside_confirmed_sessions=forward["paper_events_outside_confirmed_sessions"])

def compare(m,reports,prefix,c):
    """Compare fixed offline and later cleanly-ended forward paper positions only."""
    out=dict(status="insufficient",reasons=[],offline=None,forward=None,changes=None,alerts=[])
    paper=reports["paper"]
    if paper.get("eligible") is not True:
        return dict(out,reasons=["offline paper report ineligible"])
    if paper.get("exit_policy_id") is not None or paper.get("event_calendar_id") is not None:
        return dict(out,status="incompatible",reasons=["different offline exit or calendar experiment"])
    v=paper["validation"]
    if (not reports["audit"]["basic_quality_check"] or not v["validation_complete"] or not v["sample_minimum_met"]
            or v["halt"] is not None or v["open_position"] is not None or v["pending_unfilled"]):
        return dict(out,reasons=["offline evidence incomplete, unresolved or below native sample gate"])
    # qualification_loaded already independently checked the offline settings/account.
    out["offline"]=closed_metrics(v["closed_positions"])
    if prefix is None:
        return dict(out,reasons=["no cleanly ended forward session prefix"])
    out["forward"]=prefix["qualification_metrics"]
    out["through_seq"]=prefix["through_seq"]
    sessions=prefix["sessions"]
    s=m["settings"]
    last=reports["audit"]["last_observed"]
    checks={
        "later, separate forward sessions":bool(sessions) and number(last) and all(x["started_at"]>max(s["end"],last) for x in sessions),
        "same experiment and nominal cadence":s["cadence"]==5 and bool(sessions) and all(x["experiment_id"]==_expected_experiment(s) for x in sessions),
        "all sessions cleanly ended":bool(sessions) and all(x.get("clean_end") is True and x["recovered_open_position"] is False and x["prior_session_unclosed"] is False for x in sessions),
        "no unresolved exposure or durable halt":prefix["open_position"] is None and prefix["supervisor"]["status"]=="stopped",
        "confirmed ledger integrity":not prefix["session_integrity_issues"] and prefix["paper_events_outside_confirmed_sessions"]==0,
        "forward sampled audit":prefix["audit"]["sqlite_ok"] and bool(prefix["audit"]["counts"].get("book")) and bool(prefix["audit"]["counts"].get("trade")) and not (set(prefix["audit"]["issues"])-{"unexpected_reset"}),
        "observed day attribution":prefix["qualification_metrics"]["exits_on_unobserved_days"]==0,
    }
    out["comparability_checks"]={k:bool(v) for k,v in checks.items()}
    if not all(checks.values()):
        return dict(out,status="incompatible",reasons=[k for k,v in checks.items() if not v])
    a,b=out["offline"],out["forward"]
    if min(a["closed_trades"],b["closed_trades"])<c["min_comparison_closed"]:
        return dict(out,reasons=["closed-position sample below comparison minimum"])
    changes={k:b[k]-a[k] for k in ("mean_net_points","target_rate")}
    alerts=[]
    if -changes["mean_net_points"]>c["max_expectancy_drop_points"]:
        alerts.append(dict(code="expectancy_degradation",severity="warning",detail="Forward mean net points declined beyond prespecified threshold"))
    if -changes["target_rate"]>c["max_target_rate_drop"]:
        alerts.append(dict(code="target_rate_degradation",severity="warning",detail="Forward final-target rate declined beyond prespecified threshold"))
    return dict(out,status="degradation_alert" if alerts else "within_thresholds",changes=changes,alerts=alerts,
                reasons=["descriptive comparison; periods differ in length and conditions"])

def run(path,symbol,config,*,bundle=None,criteria=None,recording_db=None,now=None):
    c=check_config(config)
    now=time.time() if now is None else now
    if not number(now) or now<=0 or not isinstance(symbol,str) or not symbol.strip():
        raise ValueError("invalid monitor timestamp or symbol")
    if (bundle is None)!=(criteria is None) or (recording_db is not None and bundle is None):
        raise ValueError("bundle and criteria must be supplied together; recording preflight requires bundle settings")
    m,reports,digest=load_bundle(bundle,symbol) if bundle is not None else (None,None,None)
    if criteria is not None:
        check_thresholds(criteria)
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("BEGIN")
        forward=forward_report_connection(db,symbol,now)
        health=recent_health(db,symbol,now,c,m["settings"]["max_book_gap"] if m else None)
        # Stop at the first non-clean session; never silently skip a failed session.
        ends=[]
        for s in forward["sessions"]:
            if s.get("clean_end") is not True or s["prior_session_unclosed"] is not False or s["recovered_open_position"] is not False:
                break
            ends.append(s["end_seq"])
        prefix=forward_report_connection(db,symbol,now,through_seq=ends[-1]) if ends and m else None
    op=operations(forward,health,c,now)
    qualification=None
    comparison=dict(status="not_configured",alerts=[],reasons=["no verified offline research bundle"])
    if m:
        qualification=qualify_loaded(m,reports,digest,symbol,criteria,forward,now)
        comparison=compare(m,reports,prefix,c)
    recording=None
    if recording_db:
        s=m["settings"]
        recording=inspect_recording(recording_db,symbol,start=s["start"],end=s["end"],train_seconds=s["train_seconds"],
                                    test_seconds=s["test_seconds"],horizon=s["horizon"],max_book_gap=s["max_book_gap"],
                                    max_trade_gap=c["max_trade_age_seconds"],now=now)
    alerts=op["alerts"]+comparison["alerts"]
    checklist=[
        dict(item="Operational sample healthy",status="pass" if op["status"]=="observing" else "fail" if op["status"]=="blocked" else "waiting"),
        dict(item="Verified offline research criteria",status="pass" if qualification and qualification["offline_criteria_passed"] else "fail" if qualification else "waiting"),
        dict(item="Full forward paper criteria",status="pass" if qualification and qualification["forward_criteria_passed"] else "fail" if qualification and forward["supervisor"]["status"]=="halted" else "waiting" if not qualification or forward["supervisor"]["status"]!="stopped" else "fail"),
        dict(item="Later clean-session degradation comparison",status="pass" if comparison["status"]=="within_thresholds" else "fail" if comparison["status"] in ("incompatible","degradation_alert") else "waiting"),
        dict(item="Independent completeness verification",status="waiting"),
        dict(item="Live execution authorization",status="disabled"),
    ]
    if recording is not None:
        checklist.insert(0,dict(item="Offline recording coverage preflight",status="pass" if recording["status"]=="coverage_ready" else "fail" if recording["status"]=="blocked" else "waiting"))
    return dict(schema_version=1,mode="forward_operations_monitor",symbol=symbol,checked_at=now,
                through_seq=forward["through_seq"],source_manifest_sha256=digest,config=c,operations=op,health=health,
                supervisor=forward["supervisor"],forward_audit=forward["audit"],closed_session_count=len(ends),sessions_total=len(forward["sessions"]),
                comparison=comparison,qualification=qualification,recording_preflight=recording,alerts=alerts,checklist=checklist,
                completeness_verified=False,execution_enabled=False,live_probability=None,live_trading_ready=False)

def read_report(path,symbol,now=None,manifest_sha=None):
    if not path:
        return dict(status="not_configured",execution_enabled=False)
    now=time.time() if now is None else now
    try:
        r=_json(_bytes(path,8*1024*1024))
        if (r["mode"]!="forward_operations_monitor" or r["schema_version"]!=1 or r["symbol"]!=symbol
                or r["execution_enabled"] is not False or r["live_trading_ready"] is not False
                or r["completeness_verified"] is not False or r["live_probability"] is not None
                or (manifest_sha is not None and r.get("source_manifest_sha256")!=manifest_sha)):
            raise ValueError("incompatible monitor report")
        age=now-r["checked_at"]
        interval=r.get("watch_seconds",0)
        if not number(age) or age<0 or not number(interval) or interval<0:
            raise ValueError("invalid monitor time")
        if r.get("status")=="error":
            return dict(r,report_age_seconds=age,report_stale=age>max(120,2*interval))
        check_config(r["config"])
        if (r["operations"]["status"] not in ("observing","idle","degraded","blocked")
                or r["comparison"]["status"] not in ("not_configured","insufficient","incompatible","within_thresholds","degradation_alert")
                or r["alerts"]!=r["operations"]["alerts"]+r["comparison"]["alerts"]
                or r["checklist"][-1]!=dict(item="Live execution authorization",status="disabled")):
            raise ValueError("invalid monitor status")
        stale=age>max(120,2*interval)
        # Observing heartbeat/book freshness have much shorter lifetimes than disk reports.
        freshness_expired=r["operations"]["status"]=="observing" and age>r["config"]["max_book_age_seconds"]
        return dict(r,status="loaded",report_age_seconds=age,report_stale=stale,snapshot_freshness_expired=freshness_expired)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError,RecursionError):
        return dict(status="unavailable",execution_enabled=False)

def protect_output(path,inputs,bundle):
    if not path:
        return
    target=Path(path).resolve()
    if any(target==Path(str(Path(p).resolve())+suffix) for p in inputs if p for suffix in ("","-wal","-shm","-journal")) or (bundle and target.is_relative_to(Path(bundle).resolve())):
        raise ValueError("monitor output cannot overwrite inputs or bundle files")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True)
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--config",required=True)
    p.add_argument("--bundle")
    p.add_argument("--criteria")
    p.add_argument("--recording-db")
    p.add_argument("--out")
    p.add_argument("--alert-log",help="Append alert-set transitions, including clears")
    p.add_argument("--watch-seconds",type=float,default=0)
    a=p.parse_args()
    try:
        config=check_config(_json(_bytes(a.config,1024*1024)))
        criteria=check_thresholds(_json(_bytes(a.criteria,1024*1024))) if a.criteria else None
        if (a.bundle is None)!=(criteria is None) or a.recording_db and not a.bundle:
            raise ValueError("bundle and criteria must be supplied together")
        if not number(a.watch_seconds) or a.watch_seconds!=0 and a.watch_seconds<30:
            raise ValueError("watch interval must be zero or at least 30 seconds")
        inputs=[a.db,a.config,a.criteria,a.recording_db]
        protect_output(a.out,inputs+[a.alert_log],a.bundle)
        protect_output(a.alert_log,inputs+[a.out],a.bundle)
        if a.out and Path(a.out).exists():
            old=_json(_bytes(a.out,8*1024*1024))
            if old.get("mode")!="forward_operations_monitor" or old.get("symbol")!=a.symbol:
                raise ValueError("refusing to overwrite unrelated output")
    except (OSError,ValueError,TypeError,KeyError) as exc:
        p.error(str(exc))
    previous=None
    while True:
        try:
            report=run(a.db,a.symbol,config,bundle=a.bundle,criteria=criteria,recording_db=a.recording_db)
        except (OSError,ValueError,TypeError,KeyError,sqlite3.Error,ArithmeticError) as exc:
            report=dict(schema_version=1,mode="forward_operations_monitor",symbol=a.symbol,checked_at=time.time(),status="error",
                        source_manifest_sha256=None,alerts=[dict(code="monitor_error",severity="critical",detail=str(exc))],
                        completeness_verified=False,execution_enabled=False,live_probability=None,live_trading_ready=False)
        report["watch_seconds"]=a.watch_seconds
        try:
            if a.out:
                write_json(Path(a.out),report)
            signature=sorted((v["code"],v["severity"]) for v in report["alerts"])
            if a.alert_log and signature!=previous:
                with Path(a.alert_log).open("a",encoding="utf-8") as f:
                    f.write(json.dumps(dict(checked_at=report["checked_at"],symbol=a.symbol,alerts=report["alerts"],execution_enabled=False),allow_nan=False)+"\n")
            previous=signature
            print(json.dumps(report,allow_nan=False),flush=True)
        except (OSError,ValueError) as exc:
            p.error(str(exc))
        if not a.watch_seconds:
            raise SystemExit(2 if report.get("status")=="error" else 1 if report["alerts"] else 0)
        try:
            time.sleep(a.watch_seconds)
        except KeyboardInterrupt:
            return

if __name__=="__main__":
    main()
