"""Verify managed SQLite backups and rehearse recovery into isolated copies.

Never replace production journals, start services, remove backups or clear halts.
"""
import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

from automation_config import load
from automation_jobs import BACKUP_NAME
from journal import writer_lease
from production_status import read_object
from research_runner import digest,write_json

REPORT="disaster-recovery.json"
MODE="disaster_recovery"
DEFAULT_MAX_AGE=172800


def finite(x):
    return type(x) in (int,float) and math.isfinite(x)


def require(ok,message):
    if not ok:
        raise ValueError(message)


def selection(c,role,name=None):
    require(role in ("recording","paper") and c.get(role),"journal role not configured")
    root=c["work_dir"]
    directory=root/"backups"/role
    require(not any(x.is_symlink() for x in (root,root/"backups",directory)),"backup directory is a symbolic link")
    if name is None:
        names=sorted(p.name for p in directory.iterdir() if BACKUP_NAME.fullmatch(p.name)) if directory.is_dir() else []
        if not names:
            raise FileNotFoundError("no managed backup")
        name=names[-1]
    require(isinstance(name,str) and BACKUP_NAME.fullmatch(name),"invalid managed backup name")
    folder=directory/name
    require(not folder.is_symlink() and folder.is_dir(),"invalid backup directory")
    require({p.name for p in folder.iterdir()}=={"journal.sqlite","manifest.json"},"unexpected backup contents")
    db=folder/"journal.sqlite"
    require(db.is_file() and not db.is_symlink(),"invalid backup database")
    return folder,db


def inspect_db(db,symbol):
    # Standalone verified copies must not depend on any WAL/SHM sidecar.
    require(not any(Path(str(db)+s).exists() for s in ("-wal","-shm","-journal")),"unexpected SQLite sidecars")
    with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as con:
        con.execute("BEGIN")
        require(con.execute("PRAGMA integrity_check").fetchall()==[("ok",)],"SQLite integrity check failed")
        con.execute("SELECT seq,symbol,kind,exchange_ts,observed_ts,payload,schema_version FROM events LIMIT 1").fetchone()
        count,first,last,latest=con.execute("SELECT COUNT(*),MIN(seq),MAX(seq),MAX(observed_ts) FROM events WHERE symbol=?",(symbol,)).fetchone()
        require(latest is None or finite(latest),"invalid journal observation time")
    return dict(event_count=count,first_seq=first,last_seq=last,last_observed=latest)


def verified_source(c,role,now,name=None):
    folder,db=selection(c,role,name)
    m=read_object(folder/"manifest.json")
    require(m.get("schema_version")==1 and m.get("mode")=="automation_sqlite_backup"
            and m.get("name")==folder.name and m.get("symbol")==c["symbol"]
            and m.get("source")==str(c[role]["db"].resolve()) and m.get("execution_enabled") is False
            and finite(m.get("created_at")) and 0<m["created_at"]<=now
            and int(m["created_at"])==int(folder.name.split("-")[1])
            and type(m.get("event_count")) is int and m["event_count"]>=0
            and isinstance(m.get("sha256"),str) and len(m["sha256"])==64,
            "backup manifest identity or time mismatch")
    require(digest(db)==m["sha256"],"backup hash mismatch")
    info=inspect_db(db,c["symbol"])
    require(all(info[k]==m[k] for k in ("event_count","first_seq","last_seq")),"backup event bounds mismatch")
    return m,db,info


def restore_copy(c,role,destination,now,name=None):
    """Caller owns fresh destination folder, never a live journal path."""
    m,db,info=verified_source(c,role,now,name)
    require(not destination.exists() and not destination.is_symlink(),"restore destination must not exist")
    with destination.open("xb") as out, db.open("rb") as src:
        shutil.copyfileobj(src,out,length=1024*1024)
    require(digest(destination)==m["sha256"],"restored copy hash mismatch")
    restored=inspect_db(destination,c["symbol"])
    require(restored==info,"restored copy evidence mismatch")
    require(digest(db)==m["sha256"] and digest(destination)==m["sha256"],"backup or copy changed during recovery")
    return dict(status="verified",backup_name=m["name"],backup_created_at=m["created_at"],
                backup_age_seconds=now-m["created_at"],**info,
                sha256=m["sha256"],restored_copy_verified=True)


def drill(c,now=None):
    now=time.time() if now is None else now
    require(finite(now) and now>0,"invalid drill clock")
    max_age=(c.get("recovery") or {}).get("max_backup_age_seconds",DEFAULT_MAX_AGE)
    roles={}
    # Use temp space on the configured work volume to avoid silently filling a
    # different OS temp volume; never open the production source for writing.
    started=time.monotonic()
    with tempfile.TemporaryDirectory(prefix=".recovery-drill-",dir=c["work_dir"]) as temp:
        for role in ("recording","paper"):
            if not c.get(role):
                continue
            try:
                target=Path(temp)/(role+".sqlite")
                r=restore_copy(c,role,target,now)
                if r["backup_age_seconds"]>max_age:
                    r["status"]="stale_backup"
                elif r["event_count"]==0:
                    r["status"]="empty_backup"
                roles[role]=r
                target.unlink()
            except (OSError,ValueError,KeyError,TypeError,sqlite3.Error) as exc:
                # Avoid publishing host paths or raw exception payloads.
                roles[role]=dict(status="missing" if isinstance(exc,FileNotFoundError) else "invalid_or_unavailable",
                                 restored_copy_verified=False)
    status="passed" if roles and all(x["status"]=="verified" for x in roles.values()) else "blocked"
    return dict(schema_version=1,mode=MODE,symbol=c["symbol"],configuration_id=c["configuration_id"],
                checked_at=now,status=status,max_backup_age_seconds=max_age,roles=roles,
                wall_seconds=time.monotonic()-started,production_mutated=False,
                independent_role_snapshots=True,execution_enabled=False,live_probability=None)


def publish(c):
    require((c["work_dir"]/"launcher.json").is_file(),"initialize launcher work directory first")
    with writer_lease(c["work_dir"]/"recovery"):
        data=drill(c)
        write_json(c["work_dir"]/REPORT,data)
    return data


def restore(c,role,out,name=None,now=None):
    """Explicitly export one backup to a new directory; never overwrite anything."""
    now=time.time() if now is None else now
    require(finite(now) and now>0,"invalid restore clock")
    require(role in ("recording","paper") and c.get(role),"journal role not configured")
    out=Path(out).absolute()
    require(not out.exists() and not out.is_symlink() and out.parent.is_dir(),"choose a new recovery directory")
    resolved=out.resolve()
    protected=[c["work_dir"],c["source"],*(c[k]["db"] for k in ("recording","paper") if c.get(k))]
    require(not any(resolved==p.resolve() or resolved.is_relative_to(p.resolve()) or p.resolve().is_relative_to(resolved) for p in protected),
            "restore destination must be separate from production inputs/work directory")
    out.mkdir(mode=0o700,exist_ok=False)
    try:
        data=restore_copy(c,role,out/"journal.sqlite",now,name)
        result=dict(schema_version=1,mode="isolated_journal_restore",symbol=c["symbol"],role=role,
                    **data,checked_at=now,source_mutated=False,services_started=False,execution_enabled=False)
        write_json(out/"restore-manifest.json",result)
        return result
    except BaseException:
        # Only our newly reserved output folder; never prune backups.
        shutil.rmtree(out)
        raise


def read_report(root,symbol,configuration_id=None,now=None):
    now=time.time() if now is None else now
    empty=dict(status="not_configured" if root is None else "not_run",roles={},execution_enabled=False,production_mutated=False)
    if root is None:
        return empty
    path=Path(root)/REPORT
    if not path.exists() and not path.is_symlink():
        return empty
    try:
        r=read_object(path)
        require(r["mode"]==MODE and r["schema_version"]==1 and r["symbol"]==symbol
                and r["execution_enabled"] is False and r["production_mutated"] is False
                and r["live_probability"] is None and r["independent_role_snapshots"] is True
                and finite(r["checked_at"]) and 0<r["checked_at"]<=now
                and type(r["max_backup_age_seconds"]) is int and 300<=r["max_backup_age_seconds"]<=31*86400
                and isinstance(r["roles"],dict) and "recording" in r["roles"] and set(r["roles"])<={"recording","paper"}
                and all(x["status"] in ("verified","stale_backup","empty_backup","missing","invalid_or_unavailable") for x in r["roles"].values()),
                "invalid recovery report")
        expected="passed" if all(x["status"]=="verified" for x in r["roles"].values()) else "blocked"
        require(r["status"]==expected,"inconsistent recovery status")
        for row in r["roles"].values():
            if row["status"] in ("verified","stale_backup","empty_backup"):
                require(row["restored_copy_verified"] is True and finite(row["backup_created_at"])
                        and 0<row["backup_created_at"]<=r["checked_at"] and type(row["event_count"]) is int,
                        "invalid restored evidence")
        if configuration_id is not None and r["configuration_id"]!=configuration_id:
            return dict(empty,status="configuration_mismatch")
        # A verified backup may expire even if the saved drill had passed.
        age=now-r["checked_at"]
        expired=age>7*86400 or any(now-x["backup_created_at"]>r["max_backup_age_seconds"] for x in r["roles"].values() if x["status"]=="verified")
        return dict(r,status="stale" if expired and r["status"]=="passed" else r["status"],report_age_seconds=age)
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        return dict(empty,status="invalid")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",required=True)
    sub=p.add_subparsers(dest="action",required=True)
    sub.add_parser("drill")
    s=sub.add_parser("restore");s.add_argument("--role",choices=("recording","paper"),required=True)
    s.add_argument("--out",required=True);s.add_argument("--backup-name")
    a=p.parse_args()
    try:
        c=load(a.config)
        r=publish(c) if a.action=="drill" else restore(c,a.role,a.out,a.backup_name)
        print(json.dumps(r,indent=2,allow_nan=False))
        return int(r["status"] not in ("passed","verified"))
    except (OSError,ValueError,KeyError,TypeError,sqlite3.Error) as exc:
        p.error(str(exc))


if __name__=="__main__":
    raise SystemExit(main())
