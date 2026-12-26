"""Finite scheduled research, verified SQLite backups, and UTC daily summaries."""
import argparse
from contextlib import closing
from datetime import datetime,timezone,timedelta
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import time
import uuid
from automation_config import load
from signal_reports import generate as run_signal_daily
from research_runner import snapshot,digest,write_json,run as research_run
from recording_readiness import inspect
from forward_supervisor import forward_report_connection
from audit import audit_connection
from operational_reliability import inspect_connection as reliability_connection

BACKUP_NAME=re.compile(r"^backup-[0-9]{10}-[a-f0-9]{12}$")

def backup_one(source,dest,symbol,retain,now=None):
    """Publish only a verified standalone backup; prune owned backup dirs only."""
    now=time.time() if now is None else now
    if type(retain)!=int or retain<1 or not Path(source).is_file():
        raise ValueError("invalid backup input or source unavailable")
    dest=Path(dest)
    if dest.is_symlink() or dest.parent.is_symlink():
        raise ValueError("backup destination must not follow symbolic links")
    dest=dest.resolve()
    if Path(source).resolve().is_relative_to(dest):
        raise ValueError("backup destination contains source")
    dest.mkdir(parents=True,exist_ok=True)
    name=f"backup-{int(now):010d}-{uuid.uuid4().hex[:12]}"
    with tempfile.TemporaryDirectory(prefix=".pending-",dir=dest) as tmp:
        folder=Path(tmp);db=folder/"journal.sqlite"
        meta=snapshot(source,db,symbol)
        with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True)) as con:
            if con.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
                raise ValueError("backup integrity failed")
            bounds=con.execute("SELECT COUNT(*),MIN(seq),MAX(seq) FROM events WHERE symbol=?",(symbol,)).fetchone()
            if bounds!=(meta["event_count"],meta["first_seq"],meta["last_seq"]):
                raise ValueError("backup count mismatch")
        if digest(db)!=meta["sha256"]:
            raise ValueError("backup hash mismatch")
        manifest=dict(schema_version=1,mode="automation_sqlite_backup",name=name,symbol=symbol,created_at=now,source=str(Path(source).resolve()),**meta,execution_enabled=False)
        write_json(folder/"manifest.json",manifest)
        folder.rename(dest/name)
    owned=[]
    for d in dest.iterdir():
        if d.is_symlink() or not d.is_dir() or not BACKUP_NAME.fullmatch(d.name):
            continue
        if {x.name for x in d.iterdir()}!={"journal.sqlite","manifest.json"} or any(x.is_symlink() or not x.is_file() for x in d.iterdir()):
            continue
        try:
            m=json.loads((d/"manifest.json").read_text())
            if (m["mode"]=="automation_sqlite_backup" and m["schema_version"]==1 and m["name"]==d.name
                    and m["symbol"]==symbol and m["source"]==str(Path(source).resolve())
                    and m["execution_enabled"] is False and isinstance(m["created_at"],(float,int))
                    and m["sha256"]==digest(d/"journal.sqlite")):
                owned.append((m["created_at"],d))
        except (OSError,ValueError,KeyError,TypeError):
            continue
    # Always retain just-published backup even if local clock moved backwards.
    keep={dest/name}
    keep.update(d for _,d in sorted((x for x in owned if x[1]!=dest/name),reverse=True)[:retain-1])
    for _,d in owned:
        if d not in keep:
            shutil.rmtree(d)
    return manifest

def run_backup(c):
    result={}
    for role in ("recording","paper"):
        if c[role]:
            try:
                result[role]=backup_one(c[role]["db"],c["work_dir"]/"backups"/role,c["symbol"],c["backup"]["retain"])
            except (OSError,ValueError,sqlite3.Error) as exc:
                result[role]=dict(status="backup_error",reason=str(exc),execution_enabled=False)
    return result

def run_research(c,now=None):
    now=time.time() if now is None else now
    r=c["research"]
    end=int((now-r["lag_seconds"])//60*60)
    start=end-r["lookback_seconds"]
    root=c["work_dir"]/"research"; root.mkdir(parents=True,exist_ok=True)
    out=root/f"window-{start}-{end}"
    if out.exists():
        return dict(status="already_exists",window=str(out),execution_enabled=False)
    pre=inspect(c["recording"]["db"],c["symbol"],start=start,end=end,train_seconds=r["train_seconds"],
                test_seconds=r["test_seconds"],horizon=r["horizon"],max_book_gap=r["max_gap"],now=now)
    write_json(c["work_dir"]/"readiness.json",pre)
    if pre["status"]!="coverage_ready":
        return dict(status="waiting_for_coverage",start=start,end=end,execution_enabled=False)
    cfg=json.loads(r["config"].read_text())
    report=research_run(c["recording"]["db"],out,c["symbol"],c["recording"]["tick"],cfg,start=start,end=end,
        train_seconds=r["train_seconds"],test_seconds=r["test_seconds"],horizon=r["horizon"],max_gap=r["max_gap"],
        cost_points=r["cost_points"],target=r["target"],stop=r["stop"],min_samples=r["min_samples"],
        min_closed=r["min_closed"],calibration_min_folds=r["calibration_min_folds"])
    return dict(status="research_complete" if report["pipeline_completed"] else "research_error",
                evidence_gates_met=report["evidence_gates_met"],output=str(out),execution_enabled=False)

def report_day(now):
    return (datetime.fromtimestamp(now,timezone.utc).date()-timedelta(days=1)).isoformat()

def run_daily(c,now=None):
    now=time.time() if now is None else now
    day=report_day(now)
    root=c["work_dir"]/"daily";root.mkdir(parents=True,exist_ok=True)
    out=root/(day+".json")
    if out.exists():
        return dict(status="already_exists",output=str(out),execution_enabled=False)
    start=datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()
    end=start+86400
    # Same pinned journal prefix for each role's summary and telemetry.
    # The two independent journals are not asserted to be synchronized.
    with closing(sqlite3.connect(c["recording"]["db"].resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("BEGIN")
        a=audit_connection(db,c["symbol"])
        recording_reliability=reliability_connection(db,c["symbol"],start=start,end=end,role="recording",now=now)
    r=dict(schema_version=1,mode="automation_daily_summary",symbol=c["symbol"],configuration_id=c.get("configuration_id"),utc_day=day,checked_at=now,
           recording_audit_as_of_check=a,recording_reliability=recording_reliability,forward_reliability=None,forward_day=None,forward_status="not_configured",execution_enabled=False,live_probability=None,completeness_verified=False)
    if c["paper"]:
        try:
            with closing(sqlite3.connect(c["paper"]["db"].resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
                db.execute("BEGIN")
                f=forward_report_connection(db,c["symbol"],now)
                r["forward_reliability"]=reliability_connection(db,c["symbol"],start=start,end=end,role="paper",
                    book_gap=c["paper"]["max_book_gap"],now=now)
            r["forward_day"]=next((x for x in f["daily_observations"] if x["day"]==day),None)
            r["forward_status"]=f["supervisor"]["status"]
            r["provisional"]=True # Existing ledger may have unfinished sessions/late recorded events.
            r["open_simulated_position_at_check"]=f["open_position"] is not None
        except (OSError,ValueError,sqlite3.Error):
            r["forward_status"]="journal_unavailable"
    with out.open("x",encoding="utf-8") as file:
        file.write(json.dumps(r,indent=2,allow_nan=False)+"\n")
    return dict(status="written",output=str(out),execution_enabled=False)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--config",required=True);p.add_argument("--expected-config-id");p.add_argument("job",choices=("backup","research","daily","signal-daily","research-pipeline","system-qualification","paper-acceptance","recovery","research-lifecycle"))
    a=p.parse_args()
    try:
        c=load(a.config)
        if a.expected_config_id and c["configuration_id"]!=a.expected_config_id:
            raise ValueError("configuration changed after launcher start; restart explicitly")
        if a.job=="research-lifecycle":
            from research_lifecycle import daily
            result=daily(c)
        elif a.job=="research-pipeline":
            from research_pipeline import run
            result=run(c)
        elif a.job=="system-qualification":
            from system_qualification import run
            result=run(c)
        elif a.job=="recovery":
            from disaster_recovery import publish
            result=publish(c)
        elif a.job=="paper-acceptance":
            from paper_acceptance import publish
            if not (c["work_dir"]/"launcher.json").is_file():
                raise ValueError("initialize launcher work directory before publishing acceptance there")
            result=publish(c["work_dir"])
        else:
            result={"backup":run_backup,"research":run_research,"daily":run_daily,"signal-daily":run_signal_daily}[a.job](c)
        print(json.dumps(result,allow_nan=False))
        if a.job=="research-lifecycle" and result.get("qualification_review",{}).get("status")=="review_failed":
            raise SystemExit(1)
        if a.job=="backup" and any(v.get("status")=="backup_error" for v in result.values()):
            raise SystemExit(1)
        if a.job=="signal-daily" and result.get("status")=="partial_error":
            raise SystemExit(1)
        if a.job in ("research-pipeline","paper-acceptance") and result.get("status")=="failed":
            raise SystemExit(1)
        if a.job=="recovery" and result.get("status")!="passed":
            raise SystemExit(1)
        if a.job=="research" and result.get("status")=="research_error":
            raise SystemExit(1)
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error,ArithmeticError) as e:
        p.error(str(e))
if __name__=="__main__":
    main()
