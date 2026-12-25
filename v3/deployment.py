"""Local installation and deployment commands for simulation-only JEWELS V3."""
import argparse
from contextlib import closing
import json
import re
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time

from automation_config import load
from automation_jobs import BACKUP_NAME
from production_status import read_object, read_status
from research_runner import digest, write_json

BASE=Path(__file__).resolve().parent
DEFAULT_ENV=BASE.parent/".jewels-venv"
MARKER=".jewels-v3.json"


def interpreter(root):
    return root/("Scripts/python.exe" if sys.platform=="win32" else "bin/python")


def install(root,runner=subprocess.run):
    """Install only into a newly created or explicitly owned dedicated venv."""
    root=Path(root).absolute()
    if root.is_symlink() or root==BASE or root==BASE.parent or BASE.is_relative_to(root):
        raise ValueError("choose a dedicated virtual environment directory")
    if root.exists():
        marker=read_object(root/MARKER)
        if marker!=dict(mode="jewels_v3_virtualenv",schema_version=1,root=str(root.resolve())):
            raise ValueError("refusing to modify an unrelated environment")
        if not (root/"pyvenv.cfg").is_file() or not interpreter(root).is_file():
            raise ValueError("owned environment incomplete; use a new directory")
    else:
        if not root.parent.is_dir():
            raise ValueError("virtual environment parent must already exist")
        # Reserve the destination to avoid racing another installer.
        root.mkdir(exist_ok=False)
        runner([sys.executable,"-m","venv",str(root)],check=True)
        write_json(root/MARKER,dict(mode="jewels_v3_virtualenv",schema_version=1,root=str(root.resolve())))
    python=interpreter(root)
    runner([str(python),"-m","pip","install","-r",str(BASE/"requirements.txt")],check=True)
    runner([str(python),"-m","pip","check"],check=True)
    return dict(status="installed",python=str(python),execution_enabled=False)


def journal_storage(path,symbol,quick_check=False):
    path=Path(path)
    if not path.is_file():
        return dict(status="missing",file_bytes=None,wal_bytes=None,shm_bytes=None)
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
            db.execute("BEGIN")
            db.execute("SELECT seq,symbol,kind,observed_ts FROM events LIMIT 1").fetchone()
            pages=db.execute("PRAGMA page_count").fetchone()[0]
            size=db.execute("PRAGMA page_size").fetchone()[0]
            free=db.execute("PRAGMA freelist_count").fetchone()[0]
            last=db.execute("SELECT MAX(seq) FROM events WHERE symbol=?",(symbol,)).fetchone()[0]
            integrity=db.execute("PRAGMA quick_check").fetchall()==[("ok",)] if quick_check else None
        def size_of(p):
            try:return p.stat().st_size
            except FileNotFoundError:return 0
        return dict(status="integrity_failed" if integrity is False else "readable",file_bytes=size_of(path),
                    wal_bytes=size_of(Path(str(path)+"-wal")),shm_bytes=size_of(Path(str(path)+"-shm")),
                    logical_bytes=pages*size,freelist_bytes=free*size,last_symbol_seq=last,
                    quick_check=integrity,storage_sample_atomic=False)
    except (OSError,sqlite3.Error):
        return dict(status="unavailable",quick_check=None)


def latest_backup(root,source,symbol):
    """Inspect only the most recently named recognized backup; do not prune."""
    if root.is_symlink():
        return dict(status="unavailable")
    if not root.exists():
        return dict(status="missing")
    try:
        # Directory name has a UTC epoch and random suffix. Verify the selected
        # backup, never silently fall back to an older good copy.
        candidates=[p for p in root.iterdir() if BACKUP_NAME.fullmatch(p.name)]
        if not candidates:
            return dict(status="missing")
        folder=max(candidates,key=lambda p:p.name)
        db=folder/"journal.sqlite"
        if (folder.is_symlink() or db.is_symlink() or not db.is_file()
                or {p.name for p in folder.iterdir()}!={"journal.sqlite","manifest.json"}):
            raise ValueError("invalid backup file")
        m=read_object(folder/"manifest.json")
        if (m.get("schema_version")!=1 or m.get("mode")!="automation_sqlite_backup"
                or m.get("name")!=folder.name or m.get("symbol")!=symbol
                or m.get("source")!=str(Path(source).resolve()) or m.get("execution_enabled") is not False
                or m.get("sha256")!=digest(db) or type(m.get("event_count")) is not int):
            raise ValueError("backup identity or hash mismatch")
        with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as con:
            con.execute("BEGIN")
            if (con.execute("PRAGMA quick_check").fetchall()!=[("ok",)] or
                    con.execute("SELECT COUNT(*) FROM events WHERE symbol=?",(symbol,)).fetchone()[0]!=m["event_count"]):
                raise ValueError("backup integrity mismatch")
        return dict(status="verified",name=folder.name,event_count=m["event_count"],sha256=m["sha256"])
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError):
        return dict(status="unavailable_or_invalid")


def maintenance(c,quick_check=False,verify_backups=False):
    root=Path(c["work_dir"])
    journals={}
    for role in ("recording","paper"):
        if c[role]:
            source=c[role]["db"]
            info=journal_storage(source,c["symbol"],quick_check)
            if verify_backups:
                parent=root/"backups"
                info["latest_named_backup"]=(dict(status="unavailable") if root.is_symlink() or parent.is_symlink()
                    else latest_backup(parent/role,source,c["symbol"]))
            journals[role]=info
    volumes={}
    locations={"work":root,**{k:Path(c[k]["db"]).parent for k in ("recording","paper") if c[k]}}
    for role,p in locations.items():
        while not p.exists() and p!=p.parent:p=p.parent
        try:
            u=shutil.disk_usage(p);volumes[role]=dict(total_bytes=u.total,free_bytes=u.free)
        except OSError:
            volumes[role]=None
    return dict(mode="deployment_maintenance",symbol=c["symbol"],checked_at=time.time(),journals=journals,
                volumes=volumes,source_mutation_performed=False,execution_enabled=False,live_trading_ready=False)


def rollback_plan(repo,target):
    """Inspect an exact local revision; no checkout, reset, stop or DB mutation."""
    require=re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}",target)
    if not require:
        raise ValueError("provide an exact full Git commit SHA")
    def git(*args):
        result=subprocess.run(["git","--no-optional-locks","-C",str(repo),*args],
                              check=True,capture_output=True,text=True,timeout=15)
        return result.stdout.strip()
    current=git("rev-parse","HEAD")
    resolved=git("rev-parse","--verify",target+"^{commit}")
    if resolved!=target:
        raise ValueError("target is not the exact commit")
    git("cat-file","-e",target+":v3/deployment.py")
    dirty=bool(git("status","--porcelain","--untracked-files=no"))
    return dict(mode="deployment_rollback_plan",status="blocked_dirty_tracked_files" if dirty else "manual_review_required",
                current_commit=current,target_commit=target,tracked_changes=dirty,
                steps=["Verify backup and isolated recovery drill before maintenance",
                       "Stop launcher using current configuration; confirm clean shutdown and no unresolved paper exposure",
                       "Preserve local configuration separately; verify target configuration compatibility",
                       "Deploy target revision in a separate checkout and validate there before switching services",
                       "Run preflight and regression tests on target; start only after explicit review"],
                rollback_performed=False,production_mutated=False,execution_enabled=False)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="action",required=True)
    s=sub.add_parser("install");s.add_argument("--venv",default=str(DEFAULT_ENV))
    for action in ("check","start","stop","status","maintenance","validate"):
        s=sub.add_parser(action);s.add_argument("--config",required=True)
        if action=="stop":s.add_argument("--wait-seconds",type=float,default=90)
        if action=="maintenance":
            s.add_argument("--quick-check",action="store_true");s.add_argument("--verify-backups",action="store_true")
        if action=="validate":
            s.add_argument("--plan",required=True);s.add_argument("--out",required=True)
    s=sub.add_parser("rollback-plan");s.add_argument("--repo",default=str(BASE.parent));s.add_argument("--commit",required=True)
    s=sub.add_parser("accept");s.add_argument("--out",required=True);s.add_argument("--fixture-seconds",type=int,default=180);s.add_argument("--browser",action="store_true")
    a=p.parse_args(argv)
    try:
        if a.action=="install":
            result=install(a.venv)
        elif a.action=="rollback-plan":
            result=rollback_plan(a.repo,a.commit)
            print(json.dumps(result,indent=2,allow_nan=False))
            return int(result["tracked_changes"])
        elif a.action=="accept":
            from release_validation import run
            result=run(a.out,a.fixture_seconds,a.browser)
            print(json.dumps(result,indent=2,allow_nan=False))
            return int(not result["synthetic_checks_passed"])
        else:
            c=load(a.config)
            if a.action in ("start","check"):
                from startup_diagnostics import check
                result=check(c)
                print(json.dumps(result,indent=2),flush=True)
                if result["blocked"] or a.action=="check":
                    return int(result["blocked"])
                # Foreground supervisor in this same process, not an extra wrapper.
                from automation import main as supervisor
                supervisor(["--config",str(c["source"])])
                return 0
            if a.action=="stop":
                from launcher_control import request
                result=request(c,wait_seconds=a.wait_seconds)
                print(json.dumps(result,indent=2))
                return int(result["status"] not in ("stopped","requested","not_running","already_stopped") or result.get("shutdown_forced") is True)
            if a.action=="status":
                result=read_status(c["work_dir"],c["symbol"],configuration_id=c["configuration_id"])
            elif a.action=="maintenance":
                result=maintenance(c,a.quick_check,a.verify_backups)
                print(json.dumps(result,indent=2,allow_nan=False))
                return int(any(v["status"] in ("unavailable","integrity_failed") or
                    v.get("latest_named_backup",{}).get("status") in ("unavailable_or_invalid","unavailable") for v in result["journals"].values()))
            else:
                from validation_campaign import run
                plan=json.loads(Path(a.plan).read_text())
                if not isinstance(plan,dict) or plan.get("symbol")!=c["symbol"] or plan.get("tick")!=c["recording"]["tick"]:
                    raise ValueError("campaign symbol/tick must match the configured recording")
                result=run(c["recording"]["db"],a.out,plan,progress=lambda s:print(s,file=sys.stderr))
                print(json.dumps(dict(status=result["status"],output=a.out,execution_enabled=False)))
                return int(result["status"]!="evaluated")
        print(json.dumps(result,indent=2,allow_nan=False))
        return 0
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error,subprocess.CalledProcessError,subprocess.TimeoutExpired) as exc:
        p.error(str(exc))


if __name__=="__main__":
    sys.exit(main())
