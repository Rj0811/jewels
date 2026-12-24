"""Cooperative, incarnation-bound stop requests; never signal a saved PID."""
import math
from pathlib import Path
import re
import time

from production_status import read_object
from research_runner import write_json

RUN_ID=re.compile(r"^[a-f0-9]{32}$")


def numeric(v):
    return type(v) in (int,float) and math.isfinite(v)


def status(c):
    root=Path(c["work_dir"])
    if root.is_symlink():
        raise ValueError("launcher work directory is a symbolic link")
    path=root/"launcher.json"
    if not path.exists() and not path.is_symlink():
        return None
    r=read_object(path)
    if (r.get("schema_version")!=1 or r.get("mode")!="automation_status"
            or r.get("symbol")!=c["symbol"] or r.get("configuration_id")!=c["configuration_id"]
            or r.get("execution_enabled") is not False or r.get("live_trading_ready") is not False
            or r.get("state") not in ("starting","running","stopping","stopped")
            or not numeric(r.get("checked_at"))):
        raise ValueError("launcher status does not match this configuration")
    return r


def stop_requested(c,run_id,started_at,now=None):
    """Only this run may consume its own request. Invalid/stale files are inert."""
    now=time.time() if now is None else now
    try:
        r=read_object(Path(c["work_dir"])/"stop-request.json")
        t=r.get("requested_at")
        return bool(set(r)=={"schema_version","mode","symbol","configuration_id","run_id","requested_at","execution_enabled"}
            and r["schema_version"]==1 and r["mode"]=="automation_stop_request"
            and r["symbol"]==c["symbol"] and r["configuration_id"]==c["configuration_id"]
            and r["run_id"]==run_id and r["execution_enabled"] is False
            and numeric(t) and started_at<=t<=now)
    except (OSError,ValueError,TypeError,KeyError):
        return False


def request(c,*,wait_seconds=90,clock=time.time,monotonic=time.monotonic,sleep=time.sleep):
    if not numeric(wait_seconds) or not 0<=wait_seconds<=300:
        raise ValueError("stop wait must be between 0 and 300 seconds")
    r=status(c)
    out=dict(mode="automation_stop_result",symbol=c["symbol"],execution_enabled=False)
    if r is None:
        return dict(out,status="not_running")
    if r["state"]=="stopped":
        return dict(out,status="already_stopped",shutdown_forced=r.get("shutdown_forced"))
    run_id=r.get("run_id")
    now=clock()
    if (not isinstance(run_id,str) or not RUN_ID.fullmatch(run_id)
            or not numeric(r.get("started_at")) or not 0<r["started_at"]<=r["checked_at"]<=now
            or now-r["checked_at"]>15):
        raise ValueError("active launcher identity is missing or stale; use its foreground console to stop")
    path=Path(c["work_dir"])/"stop-request.json"
    if path.is_symlink():
        raise ValueError("stop request is a symbolic link")
    if r["state"]!="stopping":
        write_json(path,dict(schema_version=1,mode="automation_stop_request",symbol=c["symbol"],
                            configuration_id=c["configuration_id"],run_id=run_id,requested_at=now,
                            execution_enabled=False))
    if wait_seconds==0:
        return dict(out,status="requested",run_id=run_id)
    deadline=monotonic()+wait_seconds
    while True:
        current=status(c)
        if current is None or current.get("run_id")!=run_id:
            return dict(out,status="incarnation_changed",run_id=run_id)
        if current["state"]=="stopped":
            return dict(out,status="stopped",run_id=run_id,shutdown_forced=current.get("shutdown_forced"))
        remaining=deadline-monotonic()
        if remaining<=0:
            return dict(out,status="stop_not_confirmed",run_id=run_id)
        sleep(min(.25,remaining))
