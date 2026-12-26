"""Foreground supervisor for research and explicitly configured paper processes only."""
import argparse
from dataclasses import dataclass
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import signal
import subprocess
import sqlite3
from contextlib import closing
import sys
import threading
import time
import uuid
from urllib.request import Request,urlopen
from automation_config import load
from automation_jobs import report_day
from journal import writer_lease
from research_runner import write_json
from forward_monitor import read_report
from launcher_control import stop_requested,request as request_stop

BASE=Path(__file__).resolve().parent

def research_daily_needed(c,now):
    """Qualification and mature postmortem have independent day boundaries."""
    from research_lifecycle import local_day,DAYS
    from trade_postmortem import read_report as postmortem_report
    from datetime import timedelta
    root=Path(c["work_dir"])
    if not (root/DAYS/((local_day(now)-timedelta(days=1)).isoformat()+".json")).exists():return True
    r=postmortem_report(root,c["symbol"],c["configuration_id"],now=now)
    return r["status"] not in ("available","attention") or any(x.endswith("_source_unavailable") for x in r.get("alerts",[]))


def command(script,*args):
    return [sys.executable,"-u",str(BASE/script),*(str(a) for a in args)]

def feed_command(c,role):
    r=c[role]
    cmd=command("runtime.py","--db",r["db"],"--symbol",c["symbol"],"--tick",r["tick"],"--target",r["target"],"--stop",r["stop"])
    if r["historical_bootstrap"]:
        cmd+=["--historical-bootstrap"]
    if role=="recording":
        cmd+=["--cost-points",str(r["cost_points"])]
    else:
        cmd+=["--paper-config",str(r["config"]),"--entry-latency",str(r["entry_latency"]),"--paper-max-book-gap",str(r["max_book_gap"])]
        if r.get("event_calendar"):
            cmd+=["--event-calendar",str(r["event_calendar"])]
    return cmd

def services(c):
    w=c["work_dir"]
    plans={"recording":feed_command(c,"recording")}
    if c["paper"]:
        plans["paper"]=feed_command(c,"paper")
    db=(c["paper"] or c["recording"])["db"]
    if c["monitor"]:
        m=c["monitor"]
        cmd=command("forward_monitor.py","--db",db,"--symbol",c["symbol"],"--config",m["config"],
                    "--out",w/"operations.json","--alert-log",w/"alerts.jsonl","--watch-seconds",m["interval_seconds"])
        if m.get("bundle"):
            cmd+=["--bundle",str(m["bundle"]),"--criteria",str(m["criteria"]),"--recording-db",str(c["recording"]["db"])]
        plans["monitor"]=cmd
    if c.get("shadow"):
        plans["shadow"]=command("forward_shadow.py","--config",c["source"],"--expected-config-id",c["configuration_id"],"--watch")
    if c.get("research_lifecycle"):
        plans["research_lifecycle"]=command("research_lifecycle.py","--config",c["source"],"--expected-config-id",c["configuration_id"],"--watch")
    if c.get("observability"):
        plans["observability"]=command("observability.py","--config",c["source"],"--expected-config-id",c["configuration_id"],"--watch")
    if c["dashboard_port"]:
        cmd=command("api.py","--db",db,"--symbol",c["symbol"],"--port",c["dashboard_port"],"--production-dir",w,"--configuration-id",c["configuration_id"])
        cmd+=["--recording-db",str(c["recording"]["db"]),"--signal-cost-points",str(c["recording"]["cost_points"]),"--release-config",str(c["source"])]
        if c.get("dashboard_auth")=="basic":
            cmd+=["--require-auth"]
        if c["monitor"]:
            cmd+=["--operations-report",str(w/"operations.json")]
            if c["monitor"].get("bundle"):
                cmd+=["--report-dir",str(c["monitor"]["bundle"])]
        if c["research"]:
            cmd+=["--readiness-report",str(w/"readiness.json")]
        if c.get("system_qualification"):
            cmd+=["--system-qualification-config",str(c["source"])]
        plans["dashboard"]=cmd
    return plans

def telegram_credentials():
    token=os.environ.get("JEWELS_TELEGRAM_BOT_TOKEN","")
    chat=os.environ.get("JEWELS_TELEGRAM_CHAT_ID","")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+",token) or not re.fullmatch(r"-?[0-9]+|@[A-Za-z0-9_]+",chat):
        raise ValueError("Telegram enabled but valid environment credentials are missing")
    return token,chat

def notify_telegram(credentials,symbol,codes,opener=urlopen):
    """Only alert codes/severities leave the local machine. Never log credentials."""
    token,chat=credentials
    line=", ".join(f"{code} ({severity})" for code,severity in codes) or "alert set cleared"
    body=json.dumps(dict(chat_id=chat,text=f"JEWELS {symbol} paper research monitor: {line}"[:1000])).encode()
    req=Request("https://api.telegram.org/bot"+token+"/sendMessage",data=body,headers={"Content-Type":"application/json"},method="POST")
    try:
        with opener(req,timeout=5) as response:
            data=json.loads(response.read(65536))
        return data.get("ok") is True
    except Exception:
        return False

@dataclass
class Child:
    name:str
    cmd:list
    restart_limit:int
    process:object=None
    reader:object=None
    launches:int=0
    returncode:object=None
    next_start:float=0
    state:str="pending"

    def launch(self,root,now):
        self.launches+=1
        logger=logging.Logger("child."+self.name)
        handler=RotatingFileHandler(root/"logs"/(self.name+".log"),maxBytes=5*1024*1024,backupCount=3,encoding="utf-8")
        logger.addHandler(handler)
        try:
            from dashboard_security import ENV_KEYS
            excluded={"JEWELS_TELEGRAM_BOT_TOKEN","JEWELS_TELEGRAM_CHAT_ID"}
            if self.name!="dashboard" or "--require-auth" not in self.cmd:
                excluded.update(ENV_KEYS)
            env={k:v for k,v in os.environ.items() if k not in excluded}
            flags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name=="nt" else 0
            self.process=subprocess.Popen(self.cmd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,
                                          cwd=str(BASE),env=env,creationflags=flags,start_new_session=os.name!="nt")
        except (OSError,ValueError):
            handler.close();self.process=None;self.returncode=-1
            self.on_exit(now)
            return
        pipe=self.process.stdout
        def drain():
            try:
                while True:
                    chunk=pipe.readline(65536)
                    if not chunk:
                        break
                    logger.info(chunk.decode("utf-8",errors="replace").rstrip())
            finally:
                pipe.close();handler.close()
        self.reader=threading.Thread(target=drain,daemon=True);self.reader.start()
        self.state="running";self.returncode=None

    def on_exit(self,now):
        if self.reader:
            self.reader.join(timeout=2);self.reader=None
        self.process=None
        if self.launches<=self.restart_limit:
            self.state="backoff";self.next_start=now+min(300,5*2**(self.launches-1))
        else:
            self.state="stopped"

    def step(self,root,now):
        if self.process is not None:
            rc=self.process.poll()
            if rc is not None:
                self.returncode=rc;self.on_exit(now)
        if self.process is None and self.state in ("pending","backoff") and now>=self.next_start:
            self.launch(root,now)

    def request_stop(self):
        if self.process is not None and self.process.poll() is None:
            try:
                self.process.send_signal(signal.CTRL_BREAK_EVENT if os.name=="nt" else signal.SIGINT)
            except OSError:
                pass

    def finish_stop(self,grace=15):
        if self.process is None:
            return
        try:
            self.returncode=self.process.wait(timeout=grace);self.state="stopped"
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.returncode=self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill();self.returncode=self.process.wait()
            self.state="forced_stop"
        finally:
            if self.reader:self.reader.join(timeout=2)
            self.process=None

    def status(self):
        return dict(state=self.state,pid=self.process.pid if self.process else None,launches=self.launches,returncode=self.returncode)

def journal_available(path):
    try:
        with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
            db.execute("SELECT 1 FROM events LIMIT 1").fetchone()
        return True
    except (OSError,sqlite3.Error):
        return False

def plan(c):
    return dict(mode="automation_plan",symbol=c["symbol"],services=services(c),paper_enabled=c["paper"] is not None,
                jobs=({k:c[k]["interval_seconds"] if c.get(k) else None for k in ("backup","research","research_pipeline","system_qualification","paper_acceptance","recovery")} | {"research_lifecycle":3600 if c.get("research_lifecycle") else None}),
                daily_report=c["daily_report"],telegram=c["telegram"],shadow_enabled=c.get("shadow") is not None,execution_enabled=False,live_trading_ready=False)

def supervise(c):
    root=c["work_dir"];root.mkdir(parents=True,exist_ok=True)
    # Refuse an arbitrary directory with an unrelated status file.
    status_path=root/"launcher.json"
    if status_path.exists():
        old=json.loads(status_path.read_text())
        if old.get("mode")!="automation_status" or old.get("symbol")!=c["symbol"]:
            raise ValueError("unrelated launcher status file")
    elif any(x.name not in ("launcher.writer-lock.sqlite","launcher.writer-lock.sqlite-journal") for x in root.iterdir()):
        raise ValueError("new automation work directory must be empty")
    for path in root.iterdir():
        if path.is_symlink():
            raise ValueError("automation work directory contains a symbolic link")
    credentials=telegram_credentials() if c["telegram"] else None
    (root/"logs").mkdir(exist_ok=True)
    children={k:Child(k,v,0 if k=="paper" else c["max_service_restarts"]) for k,v in services(c).items()}
    run_id=uuid.uuid4().hex;started_at=time.time()
    stop=False;job=None;job_status={};last_attempt={};last_alerts=None;last_report_at=None
    def finish(signum,frame):
        nonlocal stop
        stop=True
    previous={s:signal.signal(s,finish) for s in (signal.SIGINT,signal.SIGTERM)}
    def publish(state,shutdown_forced=None):
        write_json(status_path,dict(schema_version=1,mode="automation_status",symbol=c["symbol"],checked_at=time.time(),
            state=state,run_id=run_id,started_at=started_at,shutdown_forced=shutdown_forced,configuration_id=c["configuration_id"],services={k:v.status() for k,v in children.items()},job=job.status()|{"name":job.name} if job else None,
            completed_jobs=job_status,execution_enabled=False,live_probability=None,live_trading_ready=False))
    try:
        publish("starting")
        while not stop:
            if stop_requested(c,run_id,started_at):
                break
            now=time.monotonic()
            for child in children.values():
                if child.state=="backoff" and now>=child.next_start:
                    try:
                        same=load(c["source"])["configuration_id"]==c["configuration_id"]
                    except (OSError,ValueError,KeyError,TypeError):
                        same=False
                    if not same:
                        child.state="configuration_changed"
                child.step(root,now)
            if job:
                job.step(root,now)
                if job.state=="stopped":
                    job_status[job.name]=job.status();job=None
            if job is None:
                for name,interval in (("research-lifecycle",3600 if c.get("research_lifecycle") else None),
                                      ("daily",3600 if c["daily_report"] else None),
                                      ("signal-daily",3600 if c["daily_report"] else None),
                                      ("backup",c["backup"]["interval_seconds"] if c["backup"] else None),
                                      ("research",c["research"]["interval_seconds"] if c["research"] else None),
                                      ("research-pipeline",c["research_pipeline"]["interval_seconds"] if c.get("research_pipeline") else None),
                                      ("system-qualification",c["system_qualification"]["interval_seconds"] if c.get("system_qualification") else None),
                                      ("paper-acceptance",c["paper_acceptance"]["interval_seconds"] if c.get("paper_acceptance") else None),
                                      ("recovery",c["recovery"]["interval_seconds"] if c.get("recovery") else None)):
                    if interval is None or now-last_attempt.get(name,-float("inf"))<interval:
                        continue
                    if name=="research-lifecycle" and not research_daily_needed(c,time.time()):
                        # Avoid parsing the postmortem report on every supervisor
                        # loop; reconsider at the normal hourly job cadence.
                        last_attempt[name]=now
                        continue
                    if name=="daily" and (root/"daily"/(report_day(time.time())+".json")).exists():
                        continue
                    if name not in ("paper-acceptance","recovery") and not journal_available(c["recording"]["db"]):
                        continue
                    last_attempt[name]=now
                    job=Child("job-"+name,command("automation_jobs.py","--config",c["source"],"--expected-config-id",c["configuration_id"],name),0)
                    job.step(root,now)
                    break
            if credentials:
                report=read_report(root/"operations.json",c["symbol"])
                if report.get("status") in ("loaded","error") and not report.get("report_stale") and report.get("checked_at")!=last_report_at:
                    last_report_at=report["checked_at"]
                    codes=sorted((a["code"],a["severity"]) for a in report.get("alerts",[]) if isinstance(a.get("code"),str) and re.fullmatch(r"[a-z0-9_]{1,64}",a["code"]) and a.get("severity") in ("critical","warning"))
                    if codes!=last_alerts:
                        # No resend on ambiguous delivery failure; record only success/failure and codes.
                        delivered=notify_telegram(credentials,c["symbol"],codes)
                        with (root/"notification-status.jsonl").open("a",encoding="utf-8") as f:
                            f.write(json.dumps(dict(checked_at=time.time(),codes=codes,delivered=delivered,execution_enabled=False))+"\n")
                        last_alerts=codes
            publish("running")
            time.sleep(2)
    finally:
        try:
            publish("stopping")
        except OSError:
            pass  # Reporting failure must not bypass child shutdown.
        all_children=list(children.values())+([job] if job else [])
        for child in all_children:child.request_stop()
        for child in all_children:child.finish_stop()
        publish("stopped",shutdown_forced=any(child.state=="forced_stop" for child in all_children))
        for sig,old in previous.items():signal.signal(sig,old)

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",required=True)
    mode=p.add_mutually_exclusive_group()
    mode.add_argument("--plan",action="store_true",help="Validate and print commands without starting processes")
    mode.add_argument("--check",action="store_true",help="Read-only startup diagnostics; do not launch services")
    mode.add_argument("--stop",action="store_true",help="Request graceful shutdown of the current matching launcher")
    p.add_argument("--wait-seconds",type=float,default=90,help="Stop confirmation timeout (0 requests only)")
    a=p.parse_args(argv)
    try:
        c=load(a.config)
        if a.stop:
            result=request_stop(c,wait_seconds=a.wait_seconds)
            print(json.dumps(result,indent=2))
            raise SystemExit(0 if result["status"] in ("requested","stopped","already_stopped","not_running") and result.get("shutdown_forced") is not True else 1)
        if a.check:
            from startup_diagnostics import check
            result=check(c)
            print(json.dumps(result,indent=2))
            raise SystemExit(1 if result["blocked"] else 0)
        if a.plan:
            print(json.dumps(plan(c),indent=2));return
        c["work_dir"].mkdir(parents=True,exist_ok=True)
        with writer_lease(c["work_dir"]/"launcher"):
            supervise(c)
    except (OSError,ValueError,KeyError,TypeError) as exc:
        p.error(str(exc))

if __name__=="__main__":
    main()
