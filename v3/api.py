"""Read-only local API for the V3 journal. No trading or mutation routes."""
import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from performance import summarize_paper
from dashboard_data import market_snapshot,read_reports
from regime import Bar
from structure import structure
from auction import profile
from engine import Trade
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

def read_events(path,symbol,kind=None,limit=100):
    if not 1<=limit<=1000:
        raise ValueError("limit must be 1..1000")
    uri=Path(path).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True,timeout=2)) as db:
        sql="SELECT seq,kind,exchange_ts,observed_ts,payload FROM events WHERE symbol=?"
        args=[symbol]
        if kind:
            sql+=" AND kind=?"
            args.append(kind)
        rows=db.execute(sql+" ORDER BY seq DESC LIMIT ?",[*args,limit]).fetchall()
    return [dict(seq=s,kind=k,exchange_ts=t,observed_ts=o,payload=json.loads(p))
            for s,k,t,o,p in reversed(rows)]

def handler(path,symbol,report_paths=None,readiness_path=None,qualification_path=None,qualification_manifest_sha=None,stress_path=None,optimization_path=None,operations_path=None,production_dir=None,configuration_id=None,recording_db=None,signal_cost_points=0,sensitivity_path=None,regime_optimization_path=None,execution_feasibility_path=None,quality_validation_path=None,shadow_filter_path=None,forward_shadow_path=None,shadow_walk_forward_path=None,strategy_allocation_path=None,portfolio_risk_path=None,system_qualification_config=None,auth_digest=None,release_config=None):
    report_paths=dict(report_paths or {})
    signal_db=recording_db or path
    from dashboard_security import authorized
    class Handler(BaseHTTPRequestHandler):
        server_version="JEWELS"
        sys_version=""
        def setup(self):
            super().setup()
            self.connection.settimeout(10)
        def log_request(self,code="-",size="-"):
            # Never log attacker-controlled request targets, query strings or credentials.
            self.log_message("HTTP response %s",code)
        def log_error(self,format,*args):
            self.log_message("HTTP request error")
        def end_headers(self):
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Content-Security-Policy","default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.send_header("X-Frame-Options","DENY")
            self.send_header("Referrer-Policy","no-referrer")
            self.send_header("Cross-Origin-Resource-Policy","same-origin")
            super().end_headers()
        def authenticate(self):
            if authorized(self.headers,auth_digest):
                return True
            self.send_response(401)
            self.send_header("WWW-Authenticate",'Basic realm="JEWELS dashboard", charset="UTF-8"')
            self.send_header("Content-Length","0")
            self.end_headers()
            return False
        def reject_method(self):
            if self.authenticate():
                self.send_response(405)
                self.send_header("Allow","GET")
                self.send_header("Content-Length","0")
                self.end_headers()
        do_HEAD=do_POST=do_PUT=do_DELETE=do_PATCH=do_OPTIONS=do_TRACE=do_CONNECT=reject_method
        def reply(self,status,data):
            raw=json.dumps(data,allow_nan=False).encode()
            self.send_response(status)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        def do_GET(self):
            if not self.authenticate():
                return
            url=urlsplit(self.path)
            assets={"/":("terminal.html","text/html; charset=utf-8"),
                    "/dashboard.js":("dashboard.js","text/javascript; charset=utf-8"),
                    "/dashboard.css":("dashboard.css","text/css; charset=utf-8")}
            if url.path in assets:
                name,content_type=assets[url.path]
                raw=Path(__file__).with_name(name).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type",content_type)
                self.send_header("Content-Length",str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            try:
                q=parse_qs(url.query)
                limit=int(q.get("limit",["100"])[0])
                routes={"/events":None,"/candles":"bar","/trades":"trade",
                        "/book":"book","/candidates":"candidate","/risk":"risk",
                        "/paper/exits":"paper_exit","/paper/entries":"paper_entry"}
                if url.path=="/dashboard":
                    tick=float(q["tick"][0]) if "tick" in q else None
                    self.reply(200,market_snapshot(path,symbol,tick))
                elif url.path=="/improvement-research":
                    from improvement_research import read_report
                    self.reply(200,read_report(production_dir,symbol))
                elif url.path=="/trade-postmortem":
                    from trade_postmortem import read_report
                    self.reply(200,read_report(production_dir,symbol,configuration_id))
                elif url.path=="/execution-readiness":
                    from execution_readiness import read_report
                    self.reply(200,read_report(production_dir,symbol,configuration_id))
                elif url.path=="/depth-research":
                    from depth_research import read_report
                    self.reply(200,read_report(production_dir,symbol))
                elif url.path=="/position-research":
                    from position_research import read_report
                    self.reply(200,read_report(production_dir,symbol))
                elif url.path=="/context-research":
                    from context_research import read_report
                    self.reply(200,read_report(production_dir,symbol))
                elif url.path=="/research-lifecycle":
                    from research_lifecycle import read_report
                    self.reply(200,read_report(production_dir,symbol,configuration_id))
                elif url.path=="/strategy-governance":
                    from strategy_governance import read_report
                    self.reply(200,read_report(production_dir,symbol))
                elif url.path=="/adaptive-shadow":
                    from adaptive_shadow import read_report
                    self.reply(200,read_report(production_dir,symbol))
                elif url.path=="/adaptive-qualification":
                    from adaptive_qualification import read_report
                    self.reply(200,read_report(production_dir,symbol))
                elif url.path=="/opportunity-review":
                    from opportunity_review import read_report
                    self.reply(200,read_report(production_dir,symbol))
                elif url.path=="/structure-discovery":
                    from structure_analytics import analyze
                    self.reply(200,analyze(signal_db,symbol,q.get("date",[None])[0],
                                           cost_points=float(q.get("cost_points",[str(signal_cost_points)])[0])))
                elif url.path=="/signal-analytics":
                    from signal_analytics import analyze
                    self.reply(200,analyze(signal_db,symbol,q.get("date",[None])[0],
                                           cost_points=float(q.get("cost_points",[str(signal_cost_points)])[0])))
                elif url.path=="/signal-trends":
                    from signal_reports import read_trends
                    self.reply(200,read_trends(production_dir,signal_db,symbol,signal_cost_points,
                                               days=int(q.get("days",["14"])[0])))
                elif url.path=="/release-readiness":
                    from release_qualification import review
                    if release_config is None:
                        self.reply(200,dict(status="not_configured",criteria=[],execution_enabled=False,live_trading_ready=False))
                    else:
                        self.reply(200,review(release_config,auth_mode="basic" if auth_digest is not None else "local_only"))
                elif url.path=="/security-status":
                    self.reply(200,dict(authentication="basic_required" if auth_digest is not None else "local_only_unprotected",
                        bind="loopback",transport_protection_verified=False,execution_enabled=False))
                elif url.path=="/disaster-recovery":
                    from disaster_recovery import read_report
                    self.reply(200,read_report(production_dir,symbol,configuration_id))
                elif url.path=="/observability":
                    from observability import read_status
                    self.reply(200,read_status(production_dir,symbol,configuration_id))
                elif url.path=="/production":
                    from production_status import read_status
                    self.reply(200,read_status(production_dir,symbol,configuration_id=configuration_id))
                elif url.path=="/operations":
                    from forward_monitor import read_report
                    self.reply(200,read_report(operations_path,symbol,manifest_sha=qualification_manifest_sha))
                elif url.path=="/parameter-sensitivity":
                    from parameter_sensitivity import read_report
                    configured=sensitivity_path or (Path(production_dir)/"parameter-sensitivity.json" if production_dir else None)
                    self.reply(200,read_report(configured,symbol))
                elif url.path=="/paper-acceptance":
                    from paper_acceptance import read_report
                    self.reply(200,read_report(production_dir))
                elif url.path=="/paper-execution-review":
                    from paper_execution_review import review
                    self.reply(200,review(path,symbol))
                elif url.path=="/system-qualification":
                    from system_qualification import evaluate
                    if system_qualification_config is None:
                        self.reply(200,dict(status="not_configured",paper_review_eligible=False,execution_enabled=False))
                    else:
                        self.reply(200,evaluate(system_qualification_config))
                elif url.path=="/research-pipeline":
                    from research_pipeline import read_status
                    self.reply(200,read_status(production_dir,symbol,configuration_id))
                elif url.path=="/portfolio-risk":
                    from portfolio_risk import read_report
                    configured=portfolio_risk_path or (Path(production_dir)/"portfolio-risk.json" if production_dir else None)
                    if not portfolio_risk_path:
                        from research_pipeline import report_path
                        configured=report_path(production_dir,symbol,configuration_id,"portfolio-risk") or configured
                    self.reply(200,read_report(configured,symbol))
                elif url.path=="/strategy-allocation":
                    from strategy_allocation import read_report
                    configured=strategy_allocation_path or (Path(production_dir)/"strategy-allocation.json" if production_dir else None)
                    if not strategy_allocation_path:
                        from research_pipeline import report_path
                        configured=report_path(production_dir,symbol,configuration_id,"strategy-allocation") or configured
                    self.reply(200,read_report(configured,symbol))
                elif url.path=="/shadow-walk-forward":
                    from shadow_walk_forward import read_report
                    configured=shadow_walk_forward_path or (Path(production_dir)/"shadow-walk-forward.json" if production_dir else None)
                    if not shadow_walk_forward_path:
                        from research_pipeline import report_path
                        configured=report_path(production_dir,symbol,configuration_id,"shadow-walk-forward") or configured
                    self.reply(200,read_report(configured,symbol))
                elif url.path=="/forward-shadow":
                    from forward_shadow import read_report
                    configured=forward_shadow_path or (Path(production_dir)/"forward-shadow.json" if production_dir else None)
                    self.reply(200,read_report(configured,symbol,configuration_id=configuration_id))
                elif url.path=="/shadow-filter":
                    from shadow_filter import read_report
                    configured=shadow_filter_path or (Path(production_dir)/"shadow-filter.json" if production_dir else None)
                    if not shadow_filter_path:
                        from research_pipeline import report_path
                        configured=report_path(production_dir,symbol,configuration_id,"shadow-filter") or configured
                    self.reply(200,read_report(configured,symbol))
                elif url.path=="/quality-validation":
                    from quality_validation import read_report
                    configured=quality_validation_path or (Path(production_dir)/"quality-validation.json" if production_dir else None)
                    if not quality_validation_path:
                        from research_pipeline import report_path
                        configured=report_path(production_dir,symbol,configuration_id,"quality-validation") or configured
                    self.reply(200,read_report(configured,symbol))
                elif url.path=="/execution-feasibility":
                    from execution_feasibility import read_report
                    configured=execution_feasibility_path or (Path(production_dir)/"execution-feasibility.json" if production_dir else None)
                    self.reply(200,read_report(configured,symbol))
                elif url.path=="/regime-optimization":
                    from regime_optimization import read_report
                    configured=regime_optimization_path or (Path(production_dir)/"regime-optimization.json" if production_dir else None)
                    self.reply(200,read_report(configured,symbol))
                elif url.path=="/optimization":
                    from exit_optimization import read_report
                    self.reply(200,read_report(optimization_path,symbol))
                elif url.path=="/stress":
                    from stress_test import read_report
                    self.reply(200,read_report(stress_path,symbol))
                elif url.path=="/qualification":
                    from qualification import read_report
                    self.reply(200,read_report(qualification_path,symbol,qualification_manifest_sha))
                elif url.path=="/readiness":
                    from recording_readiness import read_report
                    self.reply(200,read_report(readiness_path,symbol))
                elif url.path=="/research":
                    self.reply(200,read_reports(report_paths,symbol))
                elif url.path=="/health":
                    events=read_events(path,symbol,limit=1)
                    self.reply(200,{"mode":"paper","symbol":symbol,"database_readable":True,
                                    "last_event":events[-1] if events else None,
                                    "feed_verified":False})
                elif url.path=="/performance":
                    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
                        rows=db.execute("SELECT payload FROM events WHERE symbol=? AND kind='paper_exit' ORDER BY seq",(symbol,)).fetchall()
                    self.reply(200,summarize_paper(json.loads(r[0]) for r in rows))
                elif url.path=="/intelligence":
                    events=read_events(path,symbol,"intelligence",1)
                    resets=read_events(path,symbol,"feed_reset",1)
                    e=events[-1] if events else None
                    fresh=bool(e and 0<=time.time()-e["observed_ts"]<=15 and (not resets or e["seq"]>resets[-1]["seq"]))
                    self.reply(200,{"fresh":fresh,"report":e["payload"] if fresh else None,"decision":"WAIT"})
                elif url.path=="/overlays":
                    now=time.time()
                    events=read_events(path,symbol,"bar",1000)
                    resets=read_events(path,symbol,"feed_reset",1)
                    cutoff=resets[-1]["seq"] if resets else 0
                    bars=[Bar(e["exchange_ts"],*[float(e["payload"][k]) for k in ("open","high","low","close")]) for e in events if e["seq"]>cutoff and e["payload"]["interval"]==60]
                    trades=read_events(path,symbol,"trade",1000)
                    tick=float(q["tick"][0])
                    samples=[Trade(e["exchange_ts"],float(e["payload"]["price"]),float(e["payload"]["size"]),e["payload"]["side"]) for e in trades if e["seq"]>cutoff]
                    self.reply(200,{"structure":structure(bars,now),"auction":profile(samples,now-900,now,tick),"profile_complete":False,"observed_ts":now})
                elif url.path in routes:
                    self.reply(200,{"symbol":symbol,"events":read_events(path,symbol,routes[url.path],limit)})
                else:
                    self.reply(404,{"error":"unknown route"})
            except (ValueError,KeyError,TypeError):
                self.reply(400,{"error":"invalid request"})
            except sqlite3.Error:
                self.reply(503,{"error":"journal unavailable"})
    return Handler

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--db",default="jewels-v3.sqlite")
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--recording-db",help="Separate recording journal for signal analytics")
    p.add_argument("--signal-cost-points",type=float,default=0,help="Configured extra signal replay cost")
    p.add_argument("--port",type=int,default=8765)
    p.add_argument("--require-auth",action="store_true",help="Require dashboard credentials from environment for every route")
    p.add_argument("--release-config",help="Configured automation input for read-only local release review")
    p.add_argument("--production-dir",help="Optional configured automation work directory (read-only)")
    p.add_argument("--configuration-id",help="Expected automation configuration identity")
    p.add_argument("--system-qualification-config",help="Optional automation config for read-only current qualification")
    p.add_argument("--operations-report",help="Optional saved forward operations monitor report")
    p.add_argument("--portfolio-risk-report",help="Optional saved offline portfolio risk report")
    p.add_argument("--strategy-allocation-report",help="Optional saved strategy allocation research report")
    p.add_argument("--shadow-walk-forward-report",help="Optional saved rolling shadow threshold report")
    p.add_argument("--forward-shadow-report",help="Optional saved prospective shadow report")
    p.add_argument("--shadow-filter-report",help="Optional saved score threshold shadow comparison")
    p.add_argument("--quality-validation-report",help="Optional saved signal-quality bucket validation report")
    p.add_argument("--execution-feasibility-report",help="Optional saved transaction-cost and depth feasibility report")
    p.add_argument("--regime-optimization-report",help="Optional saved regime-routed parameter research report")
    p.add_argument("--sensitivity-report",help="Optional saved entry-parameter sensitivity report")
    p.add_argument("--optimization-report",help="Optional saved exit walk-forward report")
    p.add_argument("--stress-report",help="Optional saved scenario stress report")
    p.add_argument("--qualification-report",help="Optional saved performance qualification JSON")
    p.add_argument("--readiness-report",help="Optional recording readiness monitor JSON")
    p.add_argument("--report-dir",help="Finalized research_runner output directory")
    p.add_argument("--audit-report")
    p.add_argument("--walk-forward-report")
    p.add_argument("--ablation-report")
    p.add_argument("--paper-report")
    a=p.parse_args()
    import math
    if not math.isfinite(a.signal_cost_points) or a.signal_cost_points<0:
        p.error("invalid signal cost")
    paths=dict(audit=a.audit_report,walk_forward=a.walk_forward_report,ablation=a.ablation_report,paper=a.paper_report)
    qualification_manifest_sha=None
    if a.report_dir:
        if any(paths.values()):
            p.error("--report-dir cannot be combined with individual report flags")
        from research_runner import bundle_paths,digest
        try:
            paths=bundle_paths(a.report_dir,a.symbol)
            qualification_manifest_sha=digest(Path(a.report_dir)/"manifest.json")
        except (OSError,ValueError,KeyError,TypeError,AttributeError) as exc:
            p.error(str(exc))
    system_config=None
    if a.system_qualification_config:
        try:
            from automation_config import load
            system_config=load(a.system_qualification_config)
            if (system_config["configuration_id"]!=a.configuration_id or system_config["symbol"]!=a.symbol
                    or system_config["work_dir"]!=Path(a.production_dir).resolve()
                    or system_config["recording"]["db"]!=Path(a.recording_db or a.db).resolve()):
                raise ValueError("qualification configuration does not match dashboard")
        except (OSError,ValueError,KeyError,TypeError,AttributeError) as exc:
            p.error(str(exc))
    release_config=None
    if a.release_config:
        try:
            from automation_config import load
            release_config=load(a.release_config)
            if (release_config["configuration_id"]!=a.configuration_id or release_config["symbol"]!=a.symbol
                    or release_config["work_dir"]!=Path(a.production_dir).resolve()
                    or release_config["recording"]["db"]!=Path(a.recording_db or a.db).resolve()
                    or (release_config["paper"] or release_config["recording"])["db"]!=Path(a.db).resolve()
                    or (release_config.get("dashboard_auth")=="basic")!=a.require_auth):
                raise ValueError("release configuration does not match dashboard")
        except (OSError,ValueError,KeyError,TypeError,AttributeError) as exc:
            p.error(str(exc))
    auth_digest=None
    if a.require_auth:
        from dashboard_security import credentials
        try:
            auth_digest=credentials()
        except ValueError as exc:
            p.error(str(exc))
    with ThreadingHTTPServer(("127.0.0.1",a.port),handler(a.db,a.symbol,paths,a.readiness_report,a.qualification_report,qualification_manifest_sha,a.stress_report,a.optimization_report,a.operations_report,a.production_dir,a.configuration_id,a.recording_db,a.signal_cost_points,a.sensitivity_report,a.regime_optimization_report,a.execution_feasibility_report,a.quality_validation_report,a.shadow_filter_report,a.forward_shadow_report,a.shadow_walk_forward_report,a.strategy_allocation_report,a.portfolio_risk_report,system_config,auth_digest,release_config)) as server:
        server.serve_forever()
if __name__=="__main__":
    main()
