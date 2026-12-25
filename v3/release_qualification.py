"""Build-bound synthetic certification and independent local recording review.

No order authorization, live execution, automatic deployment, or remote verification.
"""
import argparse
import base64
import hashlib
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import tempfile
from threading import Thread
import time

from automation_config import load
from production_status import read_object,flag_contract,launcher,daily,finite
from research_runner import write_json
from journal import Journal,writer_lease
from automation_jobs import backup_one,report_day
from release_validation import run as release_smoke
from paper_acceptance import run_suite,SCENARIOS
from disaster_recovery import drill,read_report as recovery_report,selection
from observability import read_status as observer_report

CERT="release-certificate.json"
MODE="local_release_certificate"
STAGES=("integrated_release","paper_fault_acceptance","protected_dashboard","isolated_restore")
SMOKE_STAGES=("accelerated_recording","recording_preflight","offline_bundle","forward_probe",
              "disconnect_recovery","crash_recovery","qualification_and_operations","verified_backup","dashboard_http")
MIN_FIXTURE_SECONDS=3900
MAX_CERT_AGE=7*86400
MIN_DAILY_COVERAGE=.90


def require(ok,message):
    if not ok:
        raise ValueError(message)


def fingerprint():
    base=Path(__file__).resolve().parent
    files=sorted(list(base.glob("*.py"))+[base/n for n in ("terminal.html","dashboard.js","dashboard.css","requirements.txt")])
    h=hashlib.sha256()
    for p in files:
        h.update(p.name.encode()+b"\0"+hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def smoke(root,duration):
    r=release_smoke(root/"release",duration=duration,browser=False)
    require(r["synthetic_checks_passed"] is True and r["fixture_only"] is True and r["execution_enabled"] is False
            and tuple(r["stages"])==SMOKE_STAGES and all(x["status"]=="pass" for x in r["stages"].values()),
            "integrated synthetic release stages did not pass")
    return dict(stages=len(SMOKE_STAGES),fixture_seconds=duration)


def paper_faults():
    r=run_suite()
    require(r["status"]=="passed" and r["production_verified"] is False and r["execution_enabled"] is False
            and [s["scenario"] for s in r["results"]]==[s.__name__ for s in SCENARIOS]
            and all(s["passed"] is True for s in r["results"]),"paper fault scenario failed")
    return dict(scenarios=len(SCENARIOS),simulated_days=r["results"][0]["evidence"]["simulated_days"])


def protected_dashboard(root):
    from api import handler
    from dashboard_security import credentials
    path=root/"auth.sqlite"
    with Journal(path):
        pass
    password=secrets.token_urlsafe(32)
    auth=credentials({"JEWELS_DASHBOARD_USERNAME":"synthetic","JEWELS_DASHBOARD_PASSWORD":password})
    good="Basic "+base64.b64encode(("synthetic:"+password).encode()).decode()
    server=ThreadingHTTPServer(("127.0.0.1",0),handler(path,"SYNTHETIC",auth_digest=auth))
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    def request(method,route,authorized=False):
        con=HTTPConnection("127.0.0.1",server.server_port,timeout=5)
        try:
            con.request(method,route,headers={"Authorization":good} if authorized else {})
            r=con.getresponse()
            return r.status,r.read()
        finally:
            con.close()
    routes=("/","/dashboard.js","/dashboard.css","/health","/events","/production","/security-status","/disaster-recovery","/release-readiness")
    try:
        require(all(request("GET",route)==(401,b"") for route in routes),"unauthenticated route exposed")
        status,raw=request("GET","/security-status",True)
        require(status==200 and json.loads(raw)["authentication"]=="basic_required","protected status unavailable")
        require(request("POST","/health",True)[0]==405,"mutation method accepted")
        return dict(protected_routes=len(routes),authenticated_get=True,mutation_rejected=True)
    finally:
        server.shutdown();server.server_close();thread.join()


def isolated_restore(root):
    symbol="SYNTHETIC"
    db=root/"restore-source.sqlite";work=root/"restore-work";work.mkdir()
    now=int(time.time())
    with Journal(db) as j:
        j.append(symbol,"book",now-1,{},observed_ts=now-1)
    before=db.read_bytes()
    c=dict(symbol=symbol,work_dir=work,recording=dict(db=db),paper=None,recovery=None,configuration_id="synthetic")
    backup_one(db,work/"backups"/"recording",symbol,1,now=now)
    r=drill(c,now=now+1)
    require(r["status"]=="passed" and r["roles"]["recording"]["restored_copy_verified"] is True
            and db.read_bytes()==before and r["production_mutated"] is False,"isolated restore failed")
    return dict(restored_events=r["roles"]["recording"]["event_count"],source_unchanged=True)


def certify(c,duration=MIN_FIXTURE_SECONDS):
    require(type(duration)==int and 180<=duration<=7200 and duration%2==0,"fixture duration must be even 180..7200 seconds")
    root=c["work_dir"]
    # Require the initialized work directory to prevent collision with first launch.
    l=read_object(root/"launcher.json");flag_contract(l,"automation_status",c["symbol"])
    require(l.get("configuration_id")==c["configuration_id"],"launcher configuration does not match; restart explicitly")
    target=root/CERT
    require(not target.is_symlink(),"certificate path is a symbolic link")
    with writer_lease(root/"release-certification"):
        start=time.time();build=fingerprint()
        stages={}
        with tempfile.TemporaryDirectory(prefix=".release-cert-",dir=root) as tmp:
            folder=Path(tmp)
            for name,fn in (("integrated_release",lambda:smoke(folder,duration)),
                            ("paper_fault_acceptance",paper_faults),
                            ("protected_dashboard",lambda:protected_dashboard(folder)),
                            ("isolated_restore",lambda:isolated_restore(folder))):
                wall=time.monotonic()
                try:
                    stages[name]=dict(status="pass",evidence=fn())
                except Exception as exc:
                    stages[name]=dict(status="fail",error=type(exc).__name__)
                stages[name]["elapsed_seconds"]=time.monotonic()-wall
        unchanged=build==fingerprint()
        status="failed" if not unchanged or any(s["status"]!="pass" for s in stages.values()) else "insufficient" if duration<MIN_FIXTURE_SECONDS else "passed"
        r=dict(schema_version=1,mode=MODE,symbol=c["symbol"],configuration_id=c["configuration_id"],
               started_at=start,checked_at=time.time(),source_sha256=build,source_unchanged=unchanged,
               fixture_seconds=duration,status=status,stages=stages,fixture_only=True,
               production_verified=False,execution_enabled=False,live_probability=None,live_trading_ready=False)
        write_json(target,r)
        return r


def read_certificate(c,now):
    path=c["work_dir"]/CERT
    if not path.exists() and not path.is_symlink():
        return dict(status="not_run")
    try:
        r=read_object(path);flag_contract(r,MODE,c["symbol"])
        require(r["fixture_only"] is True and r["production_verified"] is False and type(r["source_unchanged"]) is bool
                and finite(r["started_at"]) and finite(r["checked_at"]) and 0<r["started_at"]<=r["checked_at"]<=now
                and type(r["fixture_seconds"]) is int and 180<=r["fixture_seconds"]<=7200 and r["fixture_seconds"]%2==0
                and set(r["stages"])==set(STAGES) and all(s["status"] in ("pass","fail") and finite(s["elapsed_seconds"]) and s["elapsed_seconds"]>=0 for s in r["stages"].values()),
                "invalid certificate")
        expected="failed" if not r["source_unchanged"] or any(s["status"]!="pass" for s in r["stages"].values()) else "insufficient" if r["fixture_seconds"]<MIN_FIXTURE_SECONDS else "passed"
        require(r["status"]==expected,"inconsistent certificate")
        if expected in ("passed","insufficient"):
            e={k:v["evidence"] for k,v in r["stages"].items()}
            require(e["integrated_release"]["stages"]==len(SMOKE_STAGES)
                    and e["integrated_release"]["fixture_seconds"]==r["fixture_seconds"]
                    and e["paper_fault_acceptance"]["scenarios"]==len(SCENARIOS)
                    and e["protected_dashboard"]["protected_routes"]==9
                    and e["protected_dashboard"]["authenticated_get"] is True
                    and e["protected_dashboard"]["mutation_rejected"] is True
                    and e["isolated_restore"]["restored_events"]>0
                    and e["isolated_restore"]["source_unchanged"] is True,"incomplete stage evidence")
        if r["configuration_id"]!=c["configuration_id"]:
            return dict(status="configuration_mismatch")
        if r["source_sha256"]!=fingerprint() or now-r["checked_at"]>MAX_CERT_AGE:
            return dict(status="stale",checked_at=r["checked_at"])
        return r
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        return dict(status="invalid")


def saved_research(c,now):
    """Report ONLY a saved research assessment; do not latch it as current authority."""
    q=c.get("system_qualification")
    if not q:
        return dict(status="not_configured",current_evaluation_performed=False)
    try:
        from system_qualification import MODE as QMODE
        path=c["work_dir"]/"system-qualification.json"
        if not path.exists() and not path.is_symlink():
            return dict(status="not_run",current_evaluation_performed=False)
        r=read_object(path,max_bytes=8*1024*1024)
        flag_contract(r,QMODE,c["symbol"])
        require(r["configuration_id"]==c["configuration_id"] and r["status"] in
                ("not_configured","disqualified","waiting_for_evidence","manual_paper_review_eligible")
                and finite(r["checked_at"]) and 0<r["checked_at"]<=now
                and r["paper_trading_ready"] is False and r["paper_review_eligible"]==(r["status"]=="manual_paper_review_eligible"),
                "invalid saved research report")
        status="stale" if now-r["checked_at"]>max(120,2*q["interval_seconds"]) else r["status"]
        return dict(status=status,checked_at=r["checked_at"],current_evaluation_performed=False)
    except FileNotFoundError:
        return dict(status="not_run",current_evaluation_performed=False)
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        return dict(status="invalid",current_evaluation_performed=False)


def review(c,now=None,auth_mode=None,include_paper=False):
    now=time.time() if now is None else now
    require(finite(now) and now>0,"invalid review time")
    root=c["work_dir"];symbol=c["symbol"];identity=c["configuration_id"]
    criteria=[]
    def add(name,state,evidence,action):
        criteria.append(dict(criterion=name,status=state,evidence=evidence,action=action))
    cert=read_certificate(c,now)
    add("Current build synthetic certificate","pass" if cert["status"]=="passed" else "fail" if cert["status"] in ("failed","invalid") else "waiting",cert["status"],"Run release certification on the installed build.")
    l=launcher(root,symbol,now,identity)
    add("Fresh matching launcher","pass" if l["status"]=="running" else "fail" if l["status"] in ("configuration_mismatch","unavailable","stale") else "waiting",l["status"],"Check deployment status and configuration.")
    from automation import services
    expected=set(services(c));reported={s["name"]:s["state"] for s in l["services"]}
    missing=sorted(k for k in expected if reported.get(k)!="running")
    add("Configured children reported running","pass" if l["status"]=="running" and not missing else "fail" if l["status"]=="running" else "waiting",
        missing,"Inspect service logs; never restart unresolved paper exposure automatically.")
    obs=observer_report(root,symbol,identity,now)
    add("Recent operational observations","pass" if obs["status"]=="healthy" else "fail" if obs["status"] in ("blocked","degraded","invalid","configuration_mismatch") else "waiting",
        obs["status"],"Review open incidents and obtain fresh healthy observations.")
    recovery=recovery_report(root,symbol,identity,now)
    recovery_ok=recovery["status"]=="passed"
    if recovery_ok:
        try:
            for role in ("recording","paper"):
                if c.get(role):
                    selection(c,role,recovery["roles"][role]["backup_name"])
        except (OSError,ValueError,KeyError,TypeError):
            recovery_ok=False
    add("Recent retained verified recovery drill","pass" if recovery_ok else "fail" if recovery["status"] in ("blocked","invalid","configuration_mismatch","passed") else "waiting",
        recovery["status"] if recovery_ok or recovery["status"]!="passed" else "verified_copy_not_retained","Run a fresh isolated restore drill; retain the verified backup.")
    # Daily reports from earlier configurations cannot establish current coverage.
    day=report_day(now);coverage=None;day_status="missing_or_unbound"
    try:
        from datetime import date
        path=root/"daily"/(day+".json")
        raw=read_object(path)
        require(raw.get("configuration_id")==identity,"daily evidence not bound to current configuration")
        d=daily(path,symbol,date.fromisoformat(day),now)
        rec=d.get("recording")
        if rec:
            day_status=rec["status"];coverage=rec["coverage_fraction"]
    except (OSError,ValueError,KeyError,TypeError):
        pass
    add("Previous UTC day recording coverage","pass" if day_status=="observed" and coverage>=MIN_DAILY_COVERAGE else "fail" if day_status=="invalid_observations" else "waiting",
        dict(day=day,status=day_status,coverage_fraction=coverage,minimum=MIN_DAILY_COVERAGE),"Collect a completed UTC day under this configuration; verify reporting.")
    if c.get("dashboard_port"):
        expected_auth=c.get("dashboard_auth")=="basic"
        auth_state="pass" if expected_auth and auth_mode=="basic" else "fail" if not expected_auth or auth_mode=="local_only" else "waiting"
        add("Protected dashboard application","pass" if auth_state=="pass" else auth_state,auth_mode or ("configured_basic_unverified" if expected_auth else "local_only"),
            "Enable application authentication and evaluate from the running dashboard; keep remote access private.")
    state="blocked" if any(x["status"]=="fail" for x in criteria) else "waiting_for_evidence" if any(x["status"]=="waiting" for x in criteria) else "local_recording_review_eligible"
    paper=dict(status="not_configured" if not c.get("paper") else "not_evaluated",current_evaluation_performed=False)
    if include_paper and c.get("paper"):
        from paper_execution_review import review as paper_review
        r=paper_review(c["paper"]["db"],symbol,now=now)
        paper=dict(status=r["status"],current_evaluation_performed=True,counts=r["counts"],issues=r["issues"],missing_evidence=r["missing_evidence"])
    return dict(schema_version=1,mode="local_release_readiness",symbol=symbol,configuration_id=identity,
                checked_at=now,status=state,criteria=criteria,certificate={k:cert[k] for k in ("status","checked_at","source_sha256","fixture_seconds","stages") if k in cert},
                saved_research=saved_research(c,now),paper_execution_review=paper,
                remote_transport_verified=False,vm_acceptance_verified=False,production_verified=False,
                live_probability=None,execution_enabled=False,live_trading_ready=False,paper_trading_ready=False)


def probe_local_auth(c):
    """Explicit loopback probe, never an external tunnel test."""
    from dashboard_security import credentials,ENV_KEYS
    import os
    port=c.get("dashboard_port")
    if not port:
        return None
    l=launcher(c["work_dir"],c["symbol"],time.time(),c["configuration_id"])
    if l["status"]!="running" or not any(s["name"]=="dashboard" and s["state"]=="running" for s in l["services"]):
        return None
    try:
        def get(header=None):
            con=HTTPConnection("127.0.0.1",port,timeout=3)
            try:
                con.request("GET","/security-status",headers={"Authorization":header} if header else {})
                r=con.getresponse()
                return r.status,r.read(65536)
            finally:
                con.close()
        status,raw=get()
        if status==200 and json.loads(raw).get("authentication")=="local_only_unprotected":
            return "local_only"
        if status==401:
            credentials()
            header="Basic "+base64.b64encode((os.environ[ENV_KEYS[0]]+":"+os.environ[ENV_KEYS[1]]).encode()).decode()
            status,raw=get(header)
            if status==200 and json.loads(raw).get("authentication")=="basic_required":
                return "basic"
    except (OSError,ValueError,KeyError,TypeError):
        pass
    return None


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",required=True)
    sub=p.add_subparsers(dest="action",required=True)
    s=sub.add_parser("certify");s.add_argument("--fixture-seconds",type=int,default=MIN_FIXTURE_SECONDS)
    s=sub.add_parser("review");s.add_argument("--include-paper",action="store_true");s.add_argument("--check-dashboard",action="store_true")
    a=p.parse_args()
    try:
        c=load(a.config)
        r=certify(c,a.fixture_seconds) if a.action=="certify" else review(c,include_paper=a.include_paper,auth_mode=probe_local_auth(c) if a.check_dashboard else None)
        print(json.dumps(r,indent=2,allow_nan=False))
        return int(r["status"] not in ("passed","local_recording_review_eligible"))
    except (ValueError,OSError,TypeError,KeyError) as exc:
        p.error(str(exc))


if __name__=="__main__":
    raise SystemExit(main())
