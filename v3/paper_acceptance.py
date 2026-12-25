"""Isolated synthetic paper-runtime acceptance tests; never a strategy or exchange qualification."""
import argparse
from dataclasses import replace
import hashlib
import json
import math
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

from journal import Journal, writer_lease
from paper import Paper
from paper_execution_review import review
from risk import Limits
from runtime import Runtime
from research_runner import write_json

SYMBOL="SYNTHETIC_ACCEPTANCE"
START=1700000100
DAYS=24
MAX_REPORT_AGE=7*86400
REPORT="paper-acceptance.json"
VERSION=1
SPEC=dict(equity=10000,point_value=1,quantity_step=1,min_quantity=1,max_quantity=10,cost_per_unit=.1)
LIMITS=Limits()


def require(ok,message):
    if not ok:
        raise RuntimeError(message)


def runtime(j,t,limits=LIMITS):
    p=Paper(j,SYMBOL,limits=limits,**SPEC)
    r=Runtime(j,SYMBOL,1,paper=p,target=12,stop=5,supervised=True)
    r.supervisor.start(t)
    return r


def book(r,t,bid=99,ask=100,qty=100):
    r.handle(dict(symbol=SYMBOL,type="l2_orderbook",timestamp=t,
                  buy=[dict(price=bid,size=qty)],sell=[dict(price=ask,size=qty)]),t)


def queue(r,t,side="BUY"):
    sign=1 if side=="BUY" else -1
    c=dict(model="synthetic_acceptance_probe",side=side,trigger_ts=t,observed_ts=t,
           entry_reference=100,stop_reference=100-sign*5,target_reference=100+sign*12,
           executable=False,entry_queued_ts=t,entry_ready_ts=t+.25)
    r.pending_entry=(c,t+.25)


def enter(r,t,side="BUY",qty=100,spread=1):
    bid,ask=(100-spread,100) if side=="BUY" else (100,100+spread)
    book(r,t,bid,ask)
    queue(r,t,side)
    book(r,t+.1,bid,ask)
    require(r.paper.position is None,"entry filled before simulated latency")
    book(r,t+.5,bid,ask,qty)
    return r.paper.position


def exit_at(r,t,price,partial=False):
    side=r.paper.position["side"]
    bid,ask=(price,price+1) if side=="BUY" else (price-1,price)
    book(r,t,bid,ask)
    require(r.paper.position is not None,"exit filled before simulated latency")
    book(r,t+.5,bid,ask,2 if partial else 100)
    if partial:
        require(r.paper.position is not None and len(r.paper.position["exit_legs"])==1,"partial exit missing")
        book(r,t+1,bid,ask)
    require(r.paper.position is None,"exit did not close")
    return r.paper.closed[-1]


def finish(r,t):
    r.supervisor.heartbeat(t)
    r.supervisor.finish(t+.1)


def reset(r,t):
    with patch("runtime.time.time",return_value=t):
        r.reset("feed_interrupted")


def latest_risk(j):
    return list(j.replay(SYMBOL,kinds=("risk",)))[-1]["payload"]


def verify_denial(j,r,expected):
    p=latest_risk(j)
    require(r.paper.position is None and p["allowed"] is False and p["reason"]==expected,
            "expected risk denial: "+expected)
    return p["reason"]


def review_clean(path,t,expected_closed):
    result=review(path,SYMBOL,now=t)
    require(not result["issues"] and result["counts"].get("paper_exit",0)==expected_closed,
            "independent reconciliation failed: "+str(result["issues"]))
    return result


def soak(path):
    # Repeated clean shutdown/recovery across simulated UTC days, alternating sides.
    for i in range(DAYS):
        t=START+86400*i
        with Journal(path) as j:
            r=runtime(j,t)
            require(r.supervisor.active and len(r.paper.closed)==i,"clean recovery mismatch")
            side="BUY" if i%2==0 else "SELL"
            require(enter(r,t,side) is not None,"soak entry failed")
            exit_at(r,t+1,112 if side=="BUY" else 88,partial=i%3==0)
            finish(r,t+3)
    result=review_clean(path,t+4,DAYS)
    require(result["status"]=="manual_review_eligible" and result["metrics"]["open_quantity"]==0,
            "complete synthetic lifecycle evidence not reconciled")
    return dict(simulated_days=DAYS,closed=DAYS,partial_exits=result["counts"]["paper_partial_exit"],
                clean_restarts=DAYS-1,reconciliation=result["status"])


def flat_disconnect(path):
    with Journal(path) as j:
        r=runtime(j,START)
        book(r,START);queue(r,START)
        reset(r,START+1)
        book(r,START+2)
        require(r.supervisor.active and r.pending_entry is None and not r.paper.position,"stale pending entry survived reset")
        require(enter(r,START+3) is not None,"could not resume flat simulation")
        exit_at(r,START+4,112)
        finish(r,START+6)
    review_clean(path,START+7,1)
    return dict(cancelled_pending=True,resumed_flat=True,closed=1)


def interrupted_partial(path):
    with Journal(path) as j:
        r=runtime(j,START)
        require(enter(r,START) is not None,"entry missing")
        book(r,START+1,112,113);book(r,START+1.5,112,113,2)
        remainder=r.paper.position["remaining"]
        reset(r,START+2)
        book(r,START+3,112,113)
        require(r.supervisor.halt_reason and r.paper.position["remaining"]==remainder and not r.paper.closed,
                "interrupted partial fill fabricated close")
        finish(r,START+4)
    with Journal(path) as j:
        r=runtime(j,START+5)
        book(r,START+6,112,113)
        require(not r.supervisor.active and r.paper.position["remaining"]==remainder and not r.paper.closed,
                "halt or partial quantity lost on restart")
        require(len(list(j.replay(SYMBOL,kinds=("paper_supervisor_halt",))))==1,"halt not durable")
    require(review(path,SYMBOL,now=START+7)["status"]=="blocked","review failed to block unresolved exposure")
    return dict(remaining_quantity=float(remainder),fabricated_exits=0,restart_halted=True)


def silent_feed(path):
    with Journal(path) as j:
        r=runtime(j,START)
        require(enter(r,START) is not None,"entry missing")
        try:
            r.check_paper_time(START+6)
        except ValueError:
            pass
        else:
            raise RuntimeError("silent feed did not fail closed")
        require(r.supervisor.halt_reason and r.paper.position and not r.paper.closed,"silent feed exposure not preserved")
    require(review(path,SYMBOL,now=START+7)["status"]=="blocked","silent feed not blocked by review")
    return dict(timer_halt=True,unresolved_position=True)


def write_failure(path,kind):
    with Journal(path) as j:
        r=runtime(j,START)
        if kind=="paper_exit":
            require(enter(r,START) is not None,"entry missing")
            book(r,START+1,112,113)
        else:
            book(r,START);queue(r,START)
        append=j.append
        def fault(symbol,event,*args,**kwargs):
            if event==kind:
                raise OSError("injected journal write failure")
            return append(symbol,event,*args,**kwargs)
        try:
            with patch.object(j,"append",side_effect=fault):
                if kind=="paper_exit":
                    book(r,START+1.5,112,113)
                else:
                    book(r,START+.5)
        except OSError:
            pass
        else:
            raise RuntimeError("injected write failure not propagated")
        require(not r.supervisor.active and not r.paper.closed and bool(r.paper.position)==(kind=="paper_exit"),
                "failed write changed lifecycle or failed to halt")
        require(not list(j.replay(SYMBOL,kinds=(kind,))),"failed event persisted")
        finish(r,START+2)
    with Journal(path) as j:
        r=runtime(j,START+3)
        require(not r.supervisor.active and bool(r.paper.position)==(kind=="paper_exit"),"write failure halt lost on restart")
    require(review(path,SYMBOL,now=START+4)["status"]=="blocked","review accepted failed write")
    return dict(failed_event=kind,durable_halt=True,fabricated_events=0)


def entry_write_failure(path):
    return write_failure(path,"paper_entry")


def exit_write_failure(path):
    return write_failure(path,"paper_exit")


def halt_write_failure(path):
    # Fail both the entry event and halt marker, then lose the process.
    with Journal(path) as j:
        r=runtime(j,START)
        book(r,START);queue(r,START)
        append=j.append
        def fault(symbol,event,*args,**kwargs):
            if event in ("paper_entry","paper_supervisor_halt"):
                raise OSError("injected unavailable ledger write")
            return append(symbol,event,*args,**kwargs)
        try:
            with patch.object(j,"append",side_effect=fault):
                book(r,START+.5)
        except OSError:
            pass
        else:
            raise RuntimeError("halt-write fault not propagated")
        require(not r.supervisor.active and not r.paper.position,"in-memory halt failed")
        require(not list(j.replay(SYMBOL,kinds=("paper_supervisor_halt",))),"fault did not suppress halt marker")
    with Journal(path) as j:
        r=runtime(j,START+2)
        require(not r.supervisor.active and not r.paper.position,"unclean flat restart did not halt")
        require(len(list(j.replay(SYMBOL,kinds=("paper_supervisor_halt",))))==1,"restart halt not persisted")
    return dict(initial_halt_marker_failed=True,unclean_flat_restart_halted=True)


def halted_end_recovery(path):
    # Successful shutdown after a failed halt-marker append must retain halt evidence.
    with Journal(path) as j:
        r=runtime(j,START)
        append=j.append
        def fault(symbol,event,*args,**kwargs):
            if event=="paper_supervisor_halt":
                raise OSError("injected halt-marker write failure")
            return append(symbol,event,*args,**kwargs)
        try:
            with patch.object(j,"append",side_effect=fault):
                r.supervisor.halt("injected emergency",START+.5)
        except OSError:
            pass
        else:
            raise RuntimeError("halt-marker fault not propagated")
        r.supervisor.finish(START+1)
    require(review(path,SYMBOL,now=START+2)["status"]=="blocked","halted end not visible")
    with Journal(path) as j:
        r=runtime(j,START+3)
        require(not r.supervisor.active,"halted end cleared on restart")
    return dict(halt_marker_failed=True,halted_shutdown_preserved=True)


def depth_and_spread(path):
    with Journal(path) as j:
        r=runtime(j,START)
        enter(r,START,qty=1)
        shallow=verify_denial(j,r,"insufficient liquidity at risk-approved entry")
        enter(r,START+1,spread=2)
        wide=verify_denial(j,r,"invalid quote")
        require(r.supervisor.active,"ordinary risk denials halted supervisor")
        finish(r,START+3)
    review_clean(path,START+4,0)
    return dict(shallow_depth=shallow,wide_spread=wide,entries=0)


def daily_loss(path):
    limits=replace(LIMITS,max_trades=10,max_consecutive_losses=10,cooldown_seconds=0)
    with Journal(path) as j:
        r=runtime(j,START,limits)
        require(enter(r,START) is not None,"entry missing")
        approved=latest_risk(j)
        trade=exit_at(r,START+1,85)  # synthetic gap through stop
        require(-trade["net"]>SPEC["equity"]*limits.daily_loss_fraction,"gap loss did not exceed daily budget")
        enter(r,START+2)
        denied=verify_denial(j,r,"daily loss limit")
        finish(r,START+4)
    review_clean(path,START+5,1)
    return dict(estimated_loss=approved["estimated_loss"],realized_loss=-trade["net"],next_entry=denied,
                stop_loss_is_not_guaranteed=True)


def trade_cap_and_cooldown(path):
    with Journal(path) as j:
        r=runtime(j,START)
        require(enter(r,START) is not None,"entry missing")
        # First loss leaves the day below the profit lock.
        exit_at(r,START+1,95)
        enter(r,START+2)
        cooldown=verify_denial(j,r,"cooldown")
        reset(r,START+305)
        require(enter(r,START+306) is not None,"post-cooldown entry blocked")
        exit_at(r,START+307,117)
        enter(r,START+308)
        cap=verify_denial(j,r,"trade or loss streak limit")
        finish(r,START+310)
    review_clean(path,START+311,2)
    return dict(cooldown=cooldown,trade_cap=cap)


def profit_lock(path):
    limits=replace(LIMITS,max_trades=10,max_consecutive_losses=10,cooldown_seconds=0)
    with Journal(path) as j:
        r=runtime(j,START,limits)
        require(enter(r,START) is not None,"entry missing")
        exit_at(r,START+1,112)
        enter(r,START+2)
        reason=verify_denial(j,r,"daily points lock")
        finish(r,START+4)
    review_clean(path,START+5,1)
    return dict(next_entry=reason)


def loss_streak(path):
    limits=replace(LIMITS,max_trades=10,max_consecutive_losses=2,cooldown_seconds=0)
    with Journal(path) as j:
        r=runtime(j,START,limits)
        for t in (START,START+2):
            require(enter(r,t) is not None,"entry missing")
            exit_at(r,t+1,95)
        enter(r,START+4)
        reason=verify_denial(j,r,"trade or loss streak limit")
        finish(r,START+6)
    review_clean(path,START+7,2)
    return dict(consecutive_losses=2,next_entry=reason)


def writer_conflict(path):
    with writer_lease(path):
        try:
            with writer_lease(path):
                raise RuntimeError("duplicate writer acquired")
        except ValueError:
            pass
    with writer_lease(path):
        pass
    return dict(duplicate_writer_rejected=True,reacquired_after_release=True)


SCENARIOS=(soak,flat_disconnect,interrupted_partial,silent_feed,entry_write_failure,exit_write_failure,
           halt_write_failure,halted_end_recovery,depth_and_spread,daily_loss,trade_cap_and_cooldown,profit_lock,loss_streak,writer_conflict)


def code_fingerprint():
    # Bind local evidence to the actual Python build, not a manually named version.
    h=hashlib.sha256()
    for p in sorted(Path(__file__).resolve().parent.glob("*.py")):
        if p.name.startswith("test_"):
            continue
        h.update(p.name.encode()+b"\0"+hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def run_suite():
    source=code_fingerprint()
    results=[]
    with tempfile.TemporaryDirectory(prefix="jewels-paper-acceptance-") as root:
        for scenario in SCENARIOS:
            try:
                evidence=scenario(Path(root)/(scenario.__name__+".sqlite"))
                results.append(dict(scenario=scenario.__name__,passed=True,evidence=evidence))
            except Exception as exc:
                results.append(dict(scenario=scenario.__name__,passed=False,error=str(exc)))
    return dict(schema_version=VERSION,mode="synthetic_operational_acceptance",checked_at=time.time(),
                source_sha256=source,status="passed" if all(r["passed"] for r in results) else "failed",
                results=results,execution_enabled=False,live_probability=None,production_verified=False)


def publish(folder):
    folder=Path(folder)
    folder.mkdir(parents=True,exist_ok=True)
    report=run_suite()
    write_json(folder/REPORT,report)
    return report


def read_report(folder,now=None):
    now=time.time() if now is None else now
    empty=dict(status="not_run",execution_enabled=False,production_verified=False,results=[])
    if folder is None:
        return empty
    path=Path(folder)/REPORT
    if path.is_symlink():
        return dict(empty,status="invalid")
    if not path.is_file():
        return empty
    try:
        if path.stat().st_size>1024*1024:
            raise ValueError("report too large")
        r=json.loads(path.read_text(encoding="utf-8"))
        # Reject nonfinite payloads even in nested evidence before HTTP serialization.
        json.dumps(r,allow_nan=False)
        valid=(r["schema_version"]==VERSION and r["mode"]=="synthetic_operational_acceptance"
               and r["execution_enabled"] is False and r["production_verified"] is False
               and r["live_probability"] is None and math.isfinite(r["checked_at"])
               and [x["scenario"] for x in r["results"]]==[s.__name__ for s in SCENARIOS]
               and all(type(x["passed"]) is bool and
                       (isinstance(x.get("evidence"),dict) if x["passed"] else isinstance(x.get("error"),str))
                       for x in r["results"]))
        require(valid,"report schema or scenario mismatch")
        expected="passed" if all(x["passed"] for x in r["results"]) else "failed"
        require(r["status"]==expected,"report status disagrees with scenarios")
        if r["source_sha256"]!=code_fingerprint() or not 0<=now-r["checked_at"]<=MAX_REPORT_AGE:
            return dict(empty,status="stale",reason="source changed or report expired")
        return r
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,AttributeError):
        return dict(empty,status="invalid")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out-dir",required=True,help="Directory for synthetic report; no production journal is opened")
    a=p.parse_args()
    r=publish(a.out_dir)
    print(json.dumps(r,indent=2,allow_nan=False))
    raise SystemExit(0 if r["status"]=="passed" else 1)


if __name__=="__main__":
    main()
