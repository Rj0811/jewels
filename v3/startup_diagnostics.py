"""Local, non-mutating preflight for an already validated automation configuration."""
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys


def check(c):
    checks=[]
    def add(name,status,detail):
        checks.append(dict(item=name,status=status,detail=detail))
    add("Configuration","pass","Syntax, paths, settings and referenced inputs validated")
    add("Python","pass" if sys.version_info>=(3,10) else "blocked","Python "+sys.version.split()[0])
    found=importlib.util.find_spec("websockets") is not None
    add("Feed dependency","pass" if found else "blocked","websockets import discoverable" if found else "Install v3/requirements.txt")
    root=Path(c["work_dir"])
    ancestor=root
    while not ancestor.exists() and ancestor!=ancestor.parent:
        ancestor=ancestor.parent
    try:
        free=shutil.disk_usage(ancestor).free
        add("Work volume","pass" if free>0 else "blocked",f"{free} free bytes; no throughput or storage budget verified")
    except OSError:
        add("Work volume","waiting","Free space unavailable")
    try:
        if root.is_symlink() or not ancestor.is_dir() or not os.access(ancestor,os.W_OK):
            add("Work directory","blocked","Not a writable regular directory or ancestor")
        elif root.exists():
            status=root/"launcher.json"
            if any(p.is_symlink() for p in root.iterdir()):
                add("Work directory","blocked","Contains symbolic links")
            elif status.exists():
                with status.open("rb") as f:
                    raw=f.read(1024*1024+1)
                saved=json.loads(raw) if len(raw)<=1024*1024 else {}
                matches=isinstance(saved,dict) and saved.get("mode")=="automation_status" and saved.get("symbol")==c["symbol"]
                add("Work directory","pass" if matches else "blocked","Existing launcher identity matches symbol" if matches else "Unrelated launcher status in directory")
            elif any(p.name not in ("launcher.writer-lock.sqlite","launcher.writer-lock.sqlite-journal") for p in root.iterdir()):
                add("Work directory","blocked","New automation work directory must be empty")
            else:
                add("Work directory","pass","Empty or reserved launcher lease only")
        else:
            add("Work directory","waiting","Will be created on explicit start")
    except (OSError,ValueError,TypeError):
        add("Work directory","blocked","Cannot validate existing work directory")
    for role in ("recording","paper"):
        if not c.get(role):
            add(role.title()+" journal","not_configured","No separate journal configured")
            continue
        path=Path(c[role]["db"])
        if not path.exists():
            add(role.title()+" journal","waiting" if os.access(path.parent,os.W_OK) else "blocked","Journal not created; explicit startup required")
            continue
        try:
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
                db.execute("SELECT seq,symbol,kind,exchange_ts,observed_ts,payload,schema_version FROM events LIMIT 1").fetchone()
            add(role.title()+" journal","pass","Existing event schema readable; full integrity not checked")
        except (OSError,sqlite3.Error):
            add(role.title()+" journal","blocked","Cannot read expected event schema")
    if c.get("dashboard_port"):
        if c.get("dashboard_auth")=="basic":
            from dashboard_security import credentials
            try:
                credentials()
                add("Dashboard access","pass","Authentication credential format present; HTTPS/private tunnel still required for remote use")
            except ValueError:
                add("Dashboard access","waiting","Protected dashboard will refuse to start without valid environment credentials; recording can continue")
        else:
            add("Dashboard access","unverified","Unauthenticated loopback only; do not forward to a public tunnel")
    if c["telegram"]:
        # Inspect only presence/format, never publish secret values or attempt delivery.
        from automation import telegram_credentials
        try:
            telegram_credentials()
            add("Telegram credentials","pass","Format present; no delivery attempted")
        except ValueError:
            add("Telegram credentials","blocked","Required environment credentials missing or invalid")
    add("Runtime and network","unverified","No service, writer lease, port bind, exchange connection or order attempted")
    return dict(mode="startup_diagnostics",symbol=c["symbol"],checks=checks,
                blocked=any(r["status"]=="blocked" for r in checks),execution_enabled=False,live_trading_ready=False)
