"""Read-only projection of configured local automation status and daily evidence."""
from datetime import datetime, timezone, timedelta
import json
import math
from pathlib import Path
import time

DAYS=14
MAX_BYTES=1024*1024
SERVICES=("recording","paper","monitor","dashboard","shadow","observability","research_lifecycle")


def finite(v):
    return type(v) in (int,float) and math.isfinite(v)


def count(v):
    return type(v) is int and 0<=v<2**53


def read_object(path,*,max_bytes=MAX_BYTES):
    if path.is_symlink() or not path.is_file():
        raise ValueError("not a regular report")
    with path.open("rb") as f:
        raw=f.read(max_bytes+1)
    if len(raw)>max_bytes:
        raise ValueError("report too large")
    r=json.loads(raw)
    if not isinstance(r,dict):
        raise ValueError("invalid report object")
    # Reject NaN, infinities and non-JSON values even in unprojected fields.
    json.dumps(r,allow_nan=False)
    return r


def flag_contract(r,mode,symbol):
    if (r.get("schema_version")!=1 or r.get("mode")!=mode or r.get("symbol")!=symbol
            or r.get("execution_enabled") is not False or r.get("live_probability") is not None
            or r.get("live_trading_ready",False) is not False):
        raise ValueError("incompatible report")


def launcher(root,symbol,now,configuration_id=None):
    path=root/"launcher.json"
    if not path.exists() and not path.is_symlink():
        return {"status":"missing","services":[]}
    try:
        r=read_object(path);flag_contract(r,"automation_status",symbol)
        t=r["checked_at"]
        if not finite(t) or not 0<t<=now or r["state"] not in ("starting","running","stopping","stopped"):
            raise ValueError("invalid launcher state or time")
        if configuration_id is not None and r.get("configuration_id")!=configuration_id:
            return {"status":"configuration_mismatch","services":[]}
        services=[]
        for name in SERVICES:
            if name not in r["services"]:
                continue
            s=r["services"][name]
            if (s["state"] not in ("pending","running","backoff","stopped","configuration_changed","stopping","forced_stop")
                    or not count(s["launches"]) or (s["returncode"] is not None and type(s["returncode"]) is not int)):
                raise ValueError("invalid service state")
            services.append(dict(name=name,state=s["state"],launches=s["launches"],returncode=s["returncode"]))
        if not services or not any(s["name"]=="recording" for s in services):
            raise ValueError("missing recording service")
        return dict(status="stale" if r["state"]!="stopped" and now-t>15 else r["state"],
                    checked_at=t,age_seconds=now-t,services=services)
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return {"status":"unavailable","services":[]}


def continuity(r,symbol,role,start,end,checked):
    if r is None:
        return None
    flag_contract(r,"operational_reliability",symbol)
    if (r["role"]!=role or r["start"]!=start or r["end"]!=end or r["checked_at"]!=checked
            or r.get("completeness_verified") is not False or r.get("process_uptime_verified") is not False
            or r["status"] not in ("observed","no_continuous_evidence","invalid_observations")):
        raise ValueError("incompatible continuity report")
    c=r["observed_coverage"]
    covered=c["covered_seconds"];longest=c["longest_continuous_seconds"]
    if (not all(finite(v) for v in (covered,longest)) or not 0<=longest<=covered<=86400
            or c["requested_seconds"]!=86400 or not count(r["through_seq"])):
        raise ValueError("invalid observed coverage")
    counts=r["counts"]
    keys=("feed_reset","unclean_session_starts","unclean_session_ends","recovered_exposure_starts","paper_supervisor_halt")
    if any(not count(counts.get(k,0)) for k in keys):
        raise ValueError("invalid interruption counts")
    return dict(status=r["status"],coverage_fraction=covered/86400,covered_seconds=covered,
                longest_continuous_seconds=longest,resets=counts.get("feed_reset",0),
                unclean_starts=counts.get("unclean_session_starts",0),unclean_ends=counts.get("unclean_session_ends",0),
                recovered_exposure=counts.get("recovered_exposure_starts",0),halts=counts.get("paper_supervisor_halt",0),
                durable_halt=r.get("durable_halt_observed") is True)


def daily(path,symbol,day,now):
    base=dict(day=day.isoformat(),status="missing",recording=None,paper=None,performance=None)
    if not path.exists() and not path.is_symlink():
        return base
    try:
        r=read_object(path);flag_contract(r,"automation_daily_summary",symbol)
        start=datetime.combine(day,datetime.min.time(),timezone.utc).timestamp();end=start+86400
        checked=r["checked_at"]
        if r["utc_day"]!=base["day"] or not finite(checked) or not end<=checked<=now or r.get("completeness_verified") is not False:
            raise ValueError("incompatible daily report")
        rec=continuity(r.get("recording_reliability"),symbol,"recording",start,end,checked)
        paper=continuity(r.get("forward_reliability"),symbol,"paper",start,end,checked)
        f=r["forward_day"];performance=None
        if f is not None:
            if (f["day"]!=base["day"] or r.get("provisional") is not True
                    or not count(f["book_observations"]) or not count(f["closed_trades"])
                    or not all(finite(f[k]) for k in ("net_points","net_account_units"))):
                raise ValueError("invalid daily performance")
            performance={k:f[k] for k in ("book_observations","closed_trades","net_points","net_account_units")}
        forward_status=r["forward_status"]
        if forward_status not in ("not_configured","journal_unavailable","not_supervised","stopped","halted","heartbeat_stale","observing","awaiting_book","awaiting_heartbeat"):
            raise ValueError("invalid saved supervisor state")
        return dict(base,status="loaded",recording=rec,paper=paper,performance=performance,
                    forward_status=forward_status,checked_at=checked)
    except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError):
        return dict(base,status="unavailable")


def read_status(root,symbol,*,configuration_id=None,now=None):
    now=time.time() if now is None else now
    out=dict(schema_version=1,mode="production_dashboard",symbol=symbol,checked_at=now,status="not_configured",
             launcher={"status":"not_configured","services":[]},days=[],totals=None,checklist=[],
             execution_enabled=False,live_probability=None,live_trading_ready=False,completeness_verified=False)
    if root is None:
        return out
    root=Path(root)
    if root.is_symlink() or (root/"daily").is_symlink():
        return dict(out,status="unavailable")
    l=launcher(root,symbol,now,configuration_id)
    today=datetime.fromtimestamp(now,timezone.utc).date()
    days=[daily(root/"daily"/(d.isoformat()+".json"),symbol,d,now)
          for d in (today-timedelta(days=i) for i in range(1,DAYS+1))]
    perf=[d["performance"] for d in days if d["performance"] is not None]
    totals=None
    if perf:
        try:
            totals=dict(reported_days=len(perf),observed_days=sum(p["book_observations"]>0 for p in perf),
                    closed_trades=sum(p["closed_trades"] for p in perf),
                    net_points=math.fsum(p["net_points"] for p in perf),
                    net_account_units=math.fsum(p["net_account_units"] for p in perf))
        except OverflowError:
            totals=None
    service={s["name"]:s["state"] for s in l["services"]}
    def service_check(name):
        if l["status"]!="running":
            return "unverified"
        return "reported_running" if service.get(name)=="running" else "not_running" if name in service else "not_configured"
    checklist=[
        {"item":"Recent saved launcher status","status":"reported_running" if l["status"]=="running" else l["status"]},
        {"item":"Recording service","status":service_check("recording")},
        {"item":"Paper service","status":service_check("paper")},
        {"item":"Previous UTC day recording continuity","status":days[0]["recording"]["status"] if days[0]["recording"] else "missing"},
        {"item":"Previous UTC day paper continuity","status":days[0]["paper"]["status"] if days[0]["paper"] else "missing"},
        {"item":"Independent feed and performance verification","status":"unverified"},
        {"item":"Live execution","status":"disabled"}]
    return dict(out,status="loaded",launcher=l,days=days,totals=totals,checklist=checklist)
