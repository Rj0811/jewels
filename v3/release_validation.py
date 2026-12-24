"""Deterministic, offline release smoke test. No exchange access or strategy qualification."""
import argparse
from contextlib import closing, contextmanager
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import time
import threading
from urllib.request import urlopen
from audit import audit
from automation_jobs import backup_one
from journal import Journal
from runtime import Runtime
from paper import Paper
from assistant import explain
from market_intelligence import assess
from recording_readiness import inspect
from research_runner import run as research_run,bundle_paths,digest,write_json
from qualification import qualify,load_bundle
from forward_monitor import run as monitor_run
from forward_supervisor import forward_report
from api import handler

SYMBOL="SYNTHETIC"
START=1700000100  # Aligned UTC fixture, not a real market observation.
CONFIG=dict(equity=10000,point_value=1,quantity_step=1,min_quantity=1,max_quantity=10,cost_per_unit=.1)
CRITERIA=dict(walk=dict(min_completed=1,min_folds=1,min_target_rate_lower=0,max_censor_rate=1,min_expectancy_points=0,
                        min_profit_factor=1,max_drawdown_points=100,min_positive_fold_fraction=0),
              calibration=dict(min_scored=1,min_forecast_coverage=0,max_brier=1,max_ece=1),
              regime=dict(required_regimes=["bullish_trend"],min_completed=1,min_expectancy_points=0,max_unknown_fraction=0),
              paper=dict(min_closed=1,min_observed_days=1,min_target_rate=0,min_expectancy_points=0,min_profit_factor=1,
                         max_drawdown_account_units=1000,min_positive_day_fraction=0,min_objective_day_fraction=0))
MONITOR=dict(recent_seconds=60,max_book_age_seconds=5,max_trade_age_seconds=30,min_comparison_closed=1,max_expectancy_drop_points=1,max_target_rate_drop=.2)

def require(condition,message):
    if not condition:
        raise RuntimeError(message)

def trade(r,t,i,price=100):
    r.handle(dict(symbol=SYMBOL,type="all_trades",timestamp=t,buyer_role="taker" if i%2 else "maker",trade_id=i,price=price,size=2),t)

def book(r,t,bid=99,ask=100):
    r.handle(dict(symbol=SYMBOL,type="l2_orderbook",timestamp=t,buy=[dict(price=bid,size=100)],sell=[dict(price=ask,size=100)]),t)

def recording(path,duration):
    """Accelerated timestamp injection via real runtime handler; no wall-time sleeps."""
    require(type(duration)==int and 180<=duration<=7200 and duration%2==0,"fixture duration must be an even 180..7200 seconds")
    snapshots=0;max_trades=0;monotonic_wait=True
    with Journal(path) as j:
        r=Runtime(j,SYMBOL,1,target=10,stop=4,cost_points=.1)
        r.emit("feed_reset",START,{"reason":"session_start"},START)
        for i,offset in enumerate(range(0,duration+1,2)):
            t=START+offset
            price=100+i%2
            trade(r,t,i,price);book(r,t,price-1,price)
            if offset%60==0 or offset==duration:
                s=r.pipeline.snapshot()
                snapshots+=1;max_trades=max(max_trades,len(r.pipeline.engine.trades))
                monotonic_wait=monotonic_wait and s["decision"]=="WAIT" and s["probability"] is None
        ctx=assess(s,r.pipeline.bars,t)
        s["intelligence_context"]=ctx
        r.emit("intelligence",t,explain(s),t)
        readiness=s["readiness"]
        require(monotonic_wait,"fixture emitted an actionable decision")
        require(len(r.pipeline.engine.trades)<=r.pipeline.engine.trades.maxlen,"trade buffer exceeded cap")
        counts=dict(trades=i+1,books=i+1,snapshots=snapshots,max_retained_trades=max_trades,
                    bars_60=len(r.pipeline.bars[60]),bars_300=len(r.pipeline.bars[300]))
        wall=time.perf_counter()
        all_count=sum(1 for _ in j.replay(SYMBOL))
        full_seconds=time.perf_counter()-wall
        wall=time.perf_counter()
        selected_count=sum(1 for _ in j.replay(SYMBOL,kinds=("candidate","intelligence")))
        selected_seconds=time.perf_counter()-wall
        recovery_scan=dict(all_decoded_rows=all_count,filtered_decoded_rows=selected_count,
                           full_scan_seconds=full_seconds,filtered_scan_seconds=selected_seconds)
    q=audit(path,SYMBOL)
    require(q["basic_quality_check"],"runtime-generated journal failed strict audit")
    require(q["counts"]["trade"]==counts["trades"] and q["counts"]["book"]==counts["books"],"event count mismatch")
    require(q["elapsed_seconds"]==duration,"fixture duration mismatch")
    if duration>=3900:
        require(readiness["profile_warmup"] and readiness["regime_ready"] and readiness["higher_structure_ready"],"extended fixture did not reach expected readiness")
    return dict(duration_simulated_seconds=duration,counts=counts,readiness=readiness,audit=q,file_bytes=path.stat().st_size,
                execution_enabled=False,recovery_scan=recovery_scan)

def paper_runtime(j,t):
    p=Paper(j,SYMBOL,**CONFIG)
    r=Runtime(j,SYMBOL,1,paper=p,target=10,stop=4,supervised=True)
    r.supervisor.start(t)
    return r,p

def fixture_entry(r,t):
    trade(r,t,1);book(r,t)
    # Explicit test probe, NOT a model-generated candidate or a performance sample.
    c=dict(model="synthetic_release_probe",side="BUY",trigger_ts=t,observed_ts=t,
           entry_reference=100,stop_reference=96,target_reference=110,executable=False)
    r.emit("candidate",t,c,t)
    r.pending_entry=(c,t+.25)
    book(r,t+1)
    require(r.paper.position is not None,"synthetic paper entry not filled")

def forward_fixture(path,t):
    with Journal(path) as j:
        r,p=paper_runtime(j,t)
        fixture_entry(r,t)
        book(r,t+2,110,111);book(r,t+3,110,111)
        require(p.position is None and len(p.closed)==1,"synthetic terminal fill not reconciled")
        r.supervisor.heartbeat(t+4);r.supervisor.finish(t+5)
    f=forward_report(path,SYMBOL,now=t+6)
    require(f["supervisor"]["status"]=="stopped" and f["qualification_metrics"]["closed_trades"]==1,"clean session recovery failed")
    return dict(clean_end=True,closed_probe_positions=1,through_seq=f["through_seq"],performance_is_synthetic=True)

def crash_fixture(path,t):
    with Journal(path) as j:
        r,p=paper_runtime(j,t);fixture_entry(r,t)
        # Simulate process loss without session-end; preserve journal.
    with Journal(path) as j:
        r,p=paper_runtime(j,t+3)
        require(r.supervisor.halt_reason is not None and p.position is not None,"recovery failed to latch halt")
        book(r,t+4,110,111)
        require(p.position is not None and not p.closed,"recovery fabricated exit after interrupted exposure")
        r.supervisor.finish(t+5)
    f=forward_report(path,SYMBOL,now=t+6)
    require(f["supervisor"]["status"]=="halted" and f["open_position"] is not None,"durable halt not visible")
    return dict(halt_reason=f["supervisor"]["halt_reason"],open_position_preserved=True,fabricated_exits=0)

def disconnect_fixture(path,t):
    with Journal(path) as j:
        r,p=paper_runtime(j,t);fixture_entry(r,t)
        try:
            book(r,t+8,110,111)
        except ValueError:
            pass
        else:
            raise RuntimeError("book continuity failure not detected")
        require(r.supervisor.halt_reason and p.position and not p.closed,"gap failed to preserve unresolved exposure")
        r.supervisor.finish(t+9)
    f=forward_report(path,SYMBOL,now=t+10)
    require(f["supervisor"]["status"]=="halted","disconnect halt not durable")
    return dict(halt_reason=f["supervisor"]["halt_reason"],open_position_preserved=True)

@contextmanager
def serve(db,bundle,ops,qual,readiness,production=None):
    server=ThreadingHTTPServer(("127.0.0.1",0),handler(db,SYMBOL,bundle_paths(bundle,SYMBOL),readiness,qual,digest(bundle/"manifest.json"),operations_path=ops,production_dir=production))
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown();server.server_close();thread.join(timeout=5)

def http_check(root,browser=False):
    from automation_jobs import run_daily
    production=root/"production-fixture"
    # The recordings are deliberately historical synthetic data, so yesterday's
    # report has no continuous evidence rather than a fabricated positive day.
    run_daily(dict(work_dir=production,symbol=SYMBOL,recording=dict(db=root/"recording.sqlite"),
                   paper=dict(db=root/"forward.sqlite",max_book_gap=5)))
    with serve(root/"forward.sqlite",root/"bundle",root/"operations.json",root/"qualification.json",root/"readiness.json",production) as url:
        endpoints={}
        for path in ("/","/dashboard.js","/dashboard.css","/dashboard?tick=1","/research","/readiness","/qualification","/operations","/optimization","/stress","/production"):
            with urlopen(url+path,timeout=10) as response:
                raw=response.read()
                require(response.status==200 and raw,"dashboard route failed: "+path)
                if response.headers.get_content_type()=="application/json":
                    data=json.loads(raw)
                    require(data.get("execution_enabled") is not True,"execution enabled by endpoint")
                    if path=="/operations":
                        require(data["status"]=="loaded","operations report was not accepted")
                    if path=="/production":
                        require(data["status"]=="loaded" and len(data["days"])==14 and not data["live_trading_ready"],"production report was not accepted")
                    if path=="/qualification":
                        require(data["status"]=="loaded" and not data["qualification_passed"],"synthetic sample improperly qualified")
                endpoints[path]=dict(status=200,bytes=len(raw))
        if browser:
            from release_browser_check import check
            endpoints["browser_forward"]=check(url,root/"screenshots-forward")
    if browser:
        with serve(root/"recording.sqlite",root/"bundle",root/"operations.json",root/"qualification.json",root/"readiness.json",production) as url:
            endpoints["browser_recording"]=check(url,root/"screenshots-recording")
    return endpoints

def run(out,duration=3900,browser=False):
    root=Path(out).resolve();root.mkdir(exist_ok=False)
    report=dict(schema_version=1,mode="synthetic_release_validation",symbol=SYMBOL,fixture_only=True,stages={},
                execution_enabled=False,live_probability=None,live_trading_ready=False,completeness_verified=False,
                external_validation=dict(real_feed="pending",real_market_performance="pending",windows="pending",telegram_delivery="pending",browser_visual="pending"))
    def stage(name,fn):
        wall=time.perf_counter();cpu=time.process_time()
        try:
            result=fn()
            report["stages"][name]=dict(status="pass",details=result)
            return result
        except Exception as exc:
            report["stages"][name]=dict(status="fail",error=type(exc).__name__+": "+str(exc))
            raise
        finally:
            report["stages"][name].update(elapsed_seconds=time.perf_counter()-wall,cpu_seconds=time.process_time()-cpu)
    try:
        db=root/"recording.sqlite"
        stage("accelerated_recording",lambda:recording(db,duration))
        original=digest(db)
        end=START+duration;start=end-120
        readiness=stage("recording_preflight",lambda:inspect(db,SYMBOL,start=start,end=end,train_seconds=40,test_seconds=40,horizon=6,max_book_gap=2,now=end))
        require(readiness["status"]=="coverage_ready","synthetic coverage unexpectedly blocked")
        # Save with actual check wall time for dashboard report validation; all market timestamps remain synthetic.
        readiness["checked_at"]=time.time()
        write_json(root/"readiness.json",readiness)
        def offline():
            m=research_run(db,root/"bundle",SYMBOL,1,CONFIG,start=start,end=end,train_seconds=40,test_seconds=40,horizon=6,max_gap=2,
                           cadence=5,cost_points=.1,target=10,stop=4,min_samples=1,min_closed=1,calibration_min_folds=1)
            require(m["pipeline_completed"] and not m["evidence_gates_met"],"no-signal synthetic evidence should complete but not qualify")
            _,_,sha=load_bundle(root/"bundle",SYMBOL)
            require(digest(db)==original,"research changed source database")
            return dict(manifest_sha256=sha,stages=m["stages"],evidence_gates_met=False)
        stage("offline_bundle",offline)
        t=end+100
        stage("forward_probe",lambda:forward_fixture(root/"forward.sqlite",t))
        stage("disconnect_recovery",lambda:disconnect_fixture(root/"disconnect.sqlite",t))
        stage("crash_recovery",lambda:crash_fixture(root/"crash.sqlite",t))
        def monitoring():
            q=qualify(root/"bundle",SYMBOL,CRITERIA,root/"forward.sqlite")
            require(not q["qualification_passed"],"synthetic evidence improperly qualified")
            write_json(root/"qualification.json",q)
            m=monitor_run(root/"forward.sqlite",SYMBOL,MONITOR,bundle=root/"bundle",criteria=CRITERIA,now=time.time())
            require(m["comparison"]["status"]=="insufficient","empty offline sample should not create degradation comparison")
            write_json(root/"operations.json",m)
            return dict(qualification_passed=False,comparison_status=m["comparison"]["status"],operations_status=m["operations"]["status"])
        stage("qualification_and_operations",monitoring)
        def backup():
            m=backup_one(db,root/"backups",SYMBOL,2)
            require(digest(db)==original,"backup changed source")
            return dict(sha256=m["sha256"],events=m["event_count"],verified=True)
        stage("verified_backup",backup)
        stage("dashboard_http_and_browser" if browser else "dashboard_http",lambda:http_check(root,browser))
        if browser:report["external_validation"]["browser_visual"]="synthetic_passed"
    except Exception as exc:
        report["error"]=str(exc)
        if browser and report["stages"].get("dashboard_http_and_browser",{}).get("status")=="fail":
            report["external_validation"]["browser_visual"]="failed_or_unavailable"
    report["synthetic_checks_passed"]=bool("error" not in report and all(s["status"]=="pass" for s in report["stages"].values()))
    try:
        import resource,sys
        peak=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        report["process_peak_rss_bytes"]=int(peak*(1 if sys.platform=="darwin" else 1024))
    except ImportError:
        report["process_peak_rss_bytes"]=None
    write_json(root/"release-report.json",report)
    return report

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",required=True,help="New directory for synthetic fixtures and report")
    p.add_argument("--fixture-seconds",type=int,default=3900)
    p.add_argument("--browser",action="store_true",help="Optional locally installed Chromium plus Playwright")
    a=p.parse_args()
    try:
        r=run(a.out,a.fixture_seconds,a.browser)
        print(json.dumps(r,indent=2,allow_nan=False))
        raise SystemExit(0 if r["synthetic_checks_passed"] else 1)
    except (OSError,ValueError) as exc:
        p.error(str(exc))
if __name__=="__main__":
    main()
