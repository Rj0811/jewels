"""Local production observability. Read-only market inputs; one bounded report writer."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import time
import uuid

from automation_config import load
from forward_monitor import read_report as monitor_report
from forward_supervisor import SESSION_KINDS,session_summary
from journal import writer_lease
from production_status import launcher, read_object
from research_runner import write_json

REPORT="observability.json"
MODE="production_observability"
DEFAULT=dict(interval_seconds=30)
MAX_HISTORY=200
MAX_DAYS=14
MIN_DISK_BYTES=1024**3
CRITICAL_DISK_BYTES=256*1024**2
MONITOR_CODES={"journal_integrity","session_integrity","future_journal_time","durable_halt","heartbeat_stale",
               "unresolved_exposure","book_stale","trade_stale","book_continuity","trade_continuity",
               "recent_reset","invalid_bars","candle_readiness","regime_warmup","paper_records_outside_session",
               "expectancy_degradation","target_rate_degradation","monitor_error"}
ACTIONS={
    "launcher":"Inspect supervisor status and launcher logs; verify configuration before restarting.",
    "service":"Inspect the service log and exit code; do not automatically restart paper exposure.",
    "journal":"Check journal path, permissions, SQLite availability and disk capacity.",
    "feed":"Check feed subscription, connectivity, clock alignment and the service log.",
    "reset":"Inspect recording log and compare the reset boundary with source coverage.",
    "storage":"Check free disk space, backup retention and WAL growth; do not delete active journals.",
    "monitor":"Inspect the monitor report and logs; keep unresolved paper exposure halted.",
}


def finite(x):
    return type(x) in (int,float) and math.isfinite(x)


def check(key,category,state,severity,detail):
    return dict(key=key,category=category,state=state,severity=severity,detail=detail,
                recommendation=ACTIONS[category])


def file_size(path):
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def journal_snapshot(path,symbol,now,book_gap=5,role="recording"):
    """Indexed queries, no scans of the market stream or WAL checkpoint."""
    result=dict(status="unavailable",streams={},recent_resets=[],reset_count_limited=False)
    path=Path(path)
    if not path.is_file():
        return result
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
            db.execute("BEGIN")
            bound=db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE symbol=?",(symbol,)).fetchone()[0]
            latest_reset=db.execute("SELECT seq FROM events WHERE symbol=? AND kind='feed_reset' AND seq<=? ORDER BY seq DESC LIMIT 1",(symbol,bound)).fetchone()
            after=latest_reset[0] if latest_reset else 0
            streams={}
            for kind,gap in (("book",book_gap),("trade",30)):
                row=db.execute("SELECT exchange_ts,observed_ts FROM events WHERE symbol=? AND kind=? AND seq>? AND seq<=? ORDER BY seq DESC LIMIT 1",(symbol,kind,after,bound)).fetchone()
                fresh=bool(row and all(finite(v) for v in row) and 0<=now-row[1]<=gap and 0<=row[1]-row[0]<=gap and 0<=now-row[0]<=gap)
                streams[kind]=dict(fresh=fresh,observed_at=row[1] if row and finite(row[1]) else None,
                                   age_seconds=now-row[1] if row and finite(row[1]) else None)
            resets=db.execute("SELECT seq,observed_ts,payload FROM events WHERE symbol=? AND kind='feed_reset' AND seq<=? ORDER BY seq DESC LIMIT 31",(symbol,bound)).fetchall()
            history=[]
            for seq,obs,raw in resets[:30]:
                if not finite(obs):
                    continue
                try:
                    reason=json.loads(raw).get("reason")
                except (ValueError,AttributeError):
                    reason=None
                if reason not in ("session_start","feed_interrupted"):
                    reason="other_or_unknown"
                before=db.execute("SELECT observed_ts FROM events WHERE symbol=? AND kind='book' AND seq<? ORDER BY seq DESC LIMIT 1",(symbol,seq)).fetchone()
                next_reset=db.execute("SELECT seq FROM events WHERE symbol=? AND kind='feed_reset' AND seq>? AND seq<=? ORDER BY seq LIMIT 1",(symbol,seq,bound)).fetchone()
                next_bound=next_reset[0] if next_reset else bound+1
                recovered=db.execute("SELECT exchange_ts,observed_ts FROM events WHERE symbol=? AND kind='book' AND seq>? AND seq<? AND observed_ts>=? AND observed_ts<=? AND observed_ts-exchange_ts BETWEEN 0 AND ? ORDER BY seq LIMIT 1",(symbol,seq,next_bound,obs,now,book_gap)).fetchone()
                # First subsequent valid book, not a claim of continuous coverage.
                recovery=(recovered[1] if recovered and all(finite(v) for v in recovered) and
                          0<=recovered[1]-recovered[0]<=book_gap and obs<=recovered[1]<=now else None)
                gap=(recovery-before[0] if recovery is not None and before and finite(before[0]) and 0<before[0]<=obs else None)
                history.append(dict(seq=seq,reset_at=obs,reason=reason,first_valid_book_at=recovery,bracketed_gap_seconds=gap))
            if role=="paper":
                states=[]
                for kind in SESSION_KINDS:
                    row=db.execute("SELECT observed_ts,payload FROM events WHERE symbol=? AND kind=? AND seq<=? ORDER BY seq DESC LIMIT 1",(symbol,kind,bound)).fetchone()
                    states.append(dict(observed_ts=row[0],payload=json.loads(row[1])) if row else None)
                supervisor=session_summary(*states,now)
                # Last lifecycle entry/exit is an observed exposure indicator only.
                lifecycle=db.execute("SELECT kind FROM events WHERE symbol=? AND kind IN ('paper_entry','paper_exit') AND seq<=? ORDER BY seq DESC LIMIT 1",(symbol,bound)).fetchone()
                result["supervisor"]=supervisor
                result["open_entry_observed"]=bool(lifecycle and lifecycle[0]=="paper_entry")
            pages=db.execute("PRAGMA page_count").fetchone()[0]
            page_size=db.execute("PRAGMA page_size").fetchone()[0]
        result.update(status="readable",through_seq=bound,streams=streams,recent_resets=history,
                      reset_count_limited=len(resets)>30,logical_bytes=pages*page_size,
                      file_bytes=file_size(path),wal_bytes=file_size(Path(str(path)+"-wal")))
        return result
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,AttributeError):
        return result


def host_resources():
    # Stdlib only: no new dependency; OS-specific metrics explicitly unavailable.
    out=dict(load_average_1m=None,available_memory_bytes=None,total_memory_bytes=None)
    try:
        out["load_average_1m"]=os.getloadavg()[0]
    except (AttributeError,OSError):
        pass
    try:
        values={}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key,val=line.split(":",1)
            if key in ("MemAvailable","MemTotal"):
                values[key]=int(val.strip().split()[0])*1024
        out.update(available_memory_bytes=values.get("MemAvailable"),total_memory_bytes=values.get("MemTotal"))
    except (OSError,ValueError,IndexError):
        pass
    return out


def collect(c,now,prior):
    root=c["work_dir"]
    l=launcher(root,c["symbol"],now,c["configuration_id"])
    checks=[]
    def add(*args):
        checks.append(check(*args))
    live=l["status"]=="running"
    add("launcher","launcher","pass" if live else "unknown" if l["status"] in ("starting","stopping","stopped") else "fail","critical","Saved launcher: "+l["status"])
    # All configured services, even if absent from the status file. No observation
    # of a process is represented as unknown rather than a false recovery.
    expected=["recording"]+[k for k in ("paper","monitor","shadow","research_lifecycle") if c.get(k)]
    if c.get("dashboard_port"):
        expected.append("dashboard")
    if c.get("observability"):
        expected.append("observability")
    services={s["name"]:s for s in l["services"]}
    for role in expected:
        state=services.get(role,{}).get("state")
        add("service:"+role,"service",("pass" if state=="running" else "fail") if live else "unknown",
            "critical" if role in ("recording","paper") else "warning",role+" saved state: "+str(state or "unavailable"))
    journals={}
    for role in ("recording","paper"):
        if not c.get(role):
            continue
        cfg=c[role]
        j=journal_snapshot(cfg["db"],c["symbol"],now,cfg.get("max_book_gap",5),role)
        journals[role]=j
        readable=j["status"]=="readable"
        add("journal:"+role,"journal","pass" if readable else "fail","critical",role+" journal "+j["status"])
        for kind in ("book","trade"):
            fresh=j["streams"].get(kind,{}).get("fresh")
            add("feed:"+role+":"+kind,"feed",("pass" if fresh else "fail") if readable else "unknown",
                "critical" if kind=="book" else "warning",role+" "+kind+" "+("fresh" if fresh else "missing or stale"))
        reset=j["recent_resets"][0] if j["recent_resets"] else None
        if readable:
            pending=bool(reset and reset["reason"]!="session_start" and reset["first_valid_book_at"] is None)
            add("reset:"+role,"reset","fail" if pending else "pass","warning",
                "Latest interruption has no observed subsequent valid book" if pending else "No unresolved observed interruption")
        else:
            add("reset:"+role,"reset","unknown","warning","Journal unavailable")
        if role=="paper":
            supervisor=j.get("supervisor",{}).get("status")
            state="pass" if supervisor=="observing" else "fail" if readable and supervisor in ("halted","heartbeat_stale","stopped") else "unknown"
            add("paper:supervision","monitor",state,"critical","Paper supervisor: "+str(supervisor or "unavailable"))
            exposure=j.get("open_entry_observed")
            add("paper:exposure","monitor",("fail" if exposure and (supervisor!="observing" or not j["streams"].get("book",{}).get("fresh")) else "pass") if readable else "unknown",
                "critical","Observed entry without fresh active supervision" if exposure and state!="pass" else "Observed exposure/supervision check")
        old=prior.get("journals",{}).get(role,{})
        elapsed=now-prior.get("checked_at",now)
        if (readable and old.get("status")=="readable" and 0<elapsed<=86400 and
                j["through_seq"]>=old["through_seq"]):
            j["logical_bytes_change"]=j["logical_bytes"]-old["logical_bytes"]
            j["growth_sample_seconds"]=elapsed
        else:
            j["logical_bytes_change"]=None
            j["growth_sample_seconds"]=None
    volumes={}
    for role,path in {"work":root,**{k:c[k]["db"].parent for k in journals}}.items():
        try:
            u=shutil.disk_usage(path)
            percent=100*u.free/u.total if u.total else 0
            volumes[role]=dict(total_bytes=u.total,free_bytes=u.free,free_percent=percent)
            critical=u.free<CRITICAL_DISK_BYTES or percent<1
            low=u.free<MIN_DISK_BYTES or percent<5
            add("disk:"+role,"storage","fail" if low else "pass","critical" if critical else "warning",
                "Free disk below engineering threshold" if low else "Free disk within engineering threshold")
        except (OSError,ArithmeticError):
            volumes[role]=None
            add("disk:"+role,"storage","unknown","warning","Disk space unavailable")
    if c.get("monitor"):
        m=monitor_report(root/"operations.json",c["symbol"],now=now)
        available=m.get("status") in ("loaded","error") and not m.get("report_stale")
        add("monitor:report","monitor","pass" if available and m["status"]=="loaded" else "fail","warning","Monitor report "+("fresh" if available else "missing or stale"))
        alerts={a["code"]:a["severity"] for a in m.get("alerts",[]) if isinstance(a,dict) and a.get("code") in MONITOR_CODES and a.get("severity") in ("critical","warning")}
        for code in sorted(MONITOR_CODES):
            # No fresh valid monitor = no evidence that a prior alert cleared.
            state="fail" if available and code in alerts else "pass" if available and m["status"]=="loaded" else "unknown"
            add("monitor:"+code,"monitor",state,alerts.get(code,"warning"),code.replace("_"," "))
    return dict(checks=checks,launcher=l,journals=journals,volumes=volumes,host=host_resources())


def merge_incidents(prior,checks,now,changed=False):
    history=[dict(x) for x in prior.get("incidents",[])]
    active={x["key"]:x for x in history if x["state"]=="open"}
    if changed:
        for x in active.values():
            x.update(state="superseded",closed_at=now)
        active={}
    for c in checks:
        key=c["key"]
        x=active.get(key)
        if c["state"]=="fail":
            if x is None:
                x=dict(id=uuid.uuid4().hex,key=key,opened_at=now,state="open",occurrences=0)
                history.append(x)
            x.update(category=c["category"],severity="critical" if x.get("severity")=="critical" else c["severity"],detail=c["detail"],
                     recommendation=c["recommendation"],last_seen_at=now,occurrences=x["occurrences"]+1)
        elif c["state"]=="pass" and x:
            x.update(state="resolved",closed_at=now)
        # Unknown leaves an open incident untouched.
    opened=[x for x in history if x["state"]=="open"]
    closed=sorted((x for x in history if x["state"]!="open"),key=lambda x:x["closed_at"],reverse=True)[:MAX_HISTORY]
    return sorted(opened,key=lambda x:x["opened_at"],reverse=True)+closed


def daily(prior,checks,now):
    day=datetime.fromtimestamp(now,timezone.utc).date().isoformat()
    rows=[dict(x,services={k:dict(v) for k,v in x["services"].items()}) for x in prior.get("days",[])]
    d=next((x for x in rows if x["day"]==day),None)
    if d is None:
        d=dict(day=day,samples=0,healthy_checks=0,total_checks=0,unknown_checks=0,first_at=now,last_at=now,services={})
        rows.append(d)
    # Monitor strategy/candle alerts are reported as incidents, but not used as
    # many separate extra "healthy" checks in the infrastructure health score.
    scored=[x for x in checks if not x["key"].startswith("monitor:") or x["key"]=="monitor:report"]
    d["samples"]+=1;d["last_at"]=now
    d["healthy_checks"]+=sum(x["state"]=="pass" for x in scored)
    d["unknown_checks"]+=sum(x["state"]=="unknown" for x in scored)
    d["total_checks"]+=len(scored)
    d["health_score"]=round(100*d["healthy_checks"]/d["total_checks"],1) if d["total_checks"] else None
    for c in checks:
        if c["key"].startswith("service:"):
            s=d["services"].setdefault(c["key"].split(":",1)[1],dict(running=0,not_running=0,unknown=0))
            s[{"pass":"running","fail":"not_running","unknown":"unknown"}[c["state"]]]+=1
    return sorted(rows,key=lambda x:x["day"],reverse=True)[:MAX_DAYS]


def validate_saved(r,symbol):
    if (r["schema_version"]!=1 or r["mode"]!=MODE or r["symbol"]!=symbol or
        r["execution_enabled"] is not False or r["live_probability"] is not None or
        r["process_uptime_verified"] is not False or r["completeness_verified"] is not False or
        not finite(r["checked_at"]) or not isinstance(r["configuration_id"],str) or
        r["status"] not in ("healthy","degraded","blocked","insufficient") or
        not isinstance(r["checks"],list) or not isinstance(r["incidents"],list) or
        not isinstance(r["days"],list) or len(r["days"])>MAX_DAYS or len(r["incidents"])>MAX_HISTORY+100):
        raise ValueError("invalid observability report")
    if any(x["state"] not in ("open","resolved","superseded") or
           not finite(x["opened_at"]) or not finite(x["last_seen_at"]) or
           (x["state"]!="open" and not finite(x["closed_at"])) for x in r["incidents"]):
        raise ValueError("invalid incident history")
    if len({x["key"] for x in r["incidents"] if x["state"]=="open"})!=sum(x["state"]=="open" for x in r["incidents"]):
        raise ValueError("duplicate active incident")
    return r


def sample(c,now=None):
    now=time.time() if now is None else now
    if not finite(now) or now<=0:
        raise ValueError("invalid sample time")
    root=c["work_dir"]
    path=root/REPORT
    prior={}
    if path.exists() or path.is_symlink():
        prior=validate_saved(read_object(path),c["symbol"])
        if now<=prior["checked_at"]:
            raise ValueError("observability clock did not advance")
    changed=bool(prior and prior["configuration_id"]!=c["configuration_id"])
    data=collect(c,now,{} if changed else prior)
    checks=data["checks"]
    incidents=merge_incidents(prior,checks,now,changed)
    status=("blocked" if any(x["state"]=="open" and x["severity"]=="critical" for x in incidents)
            else "degraded" if any(x["state"]=="open" for x in incidents)
            else "insufficient" if any(x["state"]=="unknown" for x in checks) else "healthy")
    r=dict(schema_version=1,mode=MODE,symbol=c["symbol"],configuration_id=c["configuration_id"],
           checked_at=now,interval_seconds=(c.get("observability") or DEFAULT)["interval_seconds"],status=status,
           **data,incidents=incidents,days=daily({} if changed else prior,checks,now),
           execution_enabled=False,live_probability=None,process_uptime_verified=False,completeness_verified=False)
    write_json(path,r)
    return r


def read_status(root,symbol,configuration_id=None,now=None):
    now=time.time() if now is None else now
    empty=dict(status="not_configured" if root is None else "not_run",execution_enabled=False,live_probability=None,
               process_uptime_verified=False,completeness_verified=False,incidents=[],days=[],checks=[])
    if root is None:
        return empty
    path=Path(root)/REPORT
    if not path.exists() and not path.is_symlink():
        return empty
    try:
        r=validate_saved(read_object(path),symbol)
        if configuration_id is not None and r["configuration_id"]!=configuration_id:
            return dict(empty,status="configuration_mismatch")
        age=now-r["checked_at"]
        interval=r["interval_seconds"]
        if not finite(age) or age<0 or type(interval)!=int or not 10<=interval<=300:
            raise ValueError("bad sample time")
        return dict(r,status="stale" if age>max(60,interval*3) else r["status"],age_seconds=age)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
        return dict(empty,status="invalid")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",required=True)
    p.add_argument("--expected-config-id")
    p.add_argument("--watch",action="store_true")
    a=p.parse_args()
    c=load(a.config)
    if a.expected_config_id and c["configuration_id"]!=a.expected_config_id:
        p.error("configuration changed; restart launcher explicitly")
    if not c.get("observability"):
        p.error("observability disabled")
    if not (c["work_dir"]/"launcher.json").is_file():
        p.error("initialize launcher before collecting observability")
    with writer_lease(c["work_dir"]/"observability"):
        while True:
            r=sample(c)
            print(json.dumps(dict(status=r["status"],open_incidents=sum(x["state"]=="open" for x in r["incidents"]),execution_enabled=False)),flush=True)
            if not a.watch:
                break
            time.sleep(c["observability"]["interval_seconds"])


if __name__=="__main__":
    main()
