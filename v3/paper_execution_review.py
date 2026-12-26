"""Read-only reconciliation of supervised snapshot paper execution; never order authority."""
import argparse
from collections import Counter
from contextlib import closing, nullcontext
from decimal import Decimal
import json
import math
from pathlib import Path
import sqlite3
import time

from costs import estimate_linear_cost
from fills import simulate_fill
from forward_supervisor import SESSION_KINDS, session_summary
from paper import recover_paper_state

LEDGER_KINDS=("paper_entry","paper_exit_pending","paper_partial_exit","paper_exit","paper_management")
MIN_CLOSED=20


def number(x):
    d=Decimal(str(x))
    if not d.is_finite():
        raise ValueError("nonfinite evidence")
    return d


def require(condition,reason):
    if not condition:
        raise ValueError(reason)


def equal(a,b):
    return math.isclose(float(number(a)),float(number(b)),rel_tol=1e-9,abs_tol=1e-8)


def aligned(value,step):
    return number(value)>0 and number(step)>0 and number(value)%number(step)==0


def review(path,symbol,now=None,*,connection=None,through_seq=None):
    now=time.time() if now is None else now
    result=dict(symbol=symbol,checked_at=now,status="waiting_for_evidence",execution_enabled=False,
                live_probability=None,model="displayed_snapshot_only",minimum_closed=MIN_CLOSED,
                counts={},issues=[],missing_evidence=[],metrics={},supervisor=None,ledger_integrity_verified=False)
    counts=Counter()
    missing=Counter()
    quote_ages=[]
    entry_waits=[]
    exit_waits=[]
    slips=[]
    issues=result["issues"]
    try:
        require(math.isfinite(now) and now>0,"invalid review time")
        with (closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) if connection is None else nullcontext(connection)) as db:
            if connection is None:db.execute("BEGIN")
            else:require(db.in_transaction,"shared review requires pinned transaction")
            bound=db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE symbol=?",(symbol,)).fetchone()[0]
            if through_seq is not None:
                require(type(through_seq) is int and 0<=through_seq<=bound,"invalid review prefix")
                bound=through_seq
            result["through_seq"]=bound
            def events(kinds):
                sql="SELECT seq,kind,exchange_ts,observed_ts,payload FROM events WHERE symbol=? AND seq<=? AND kind IN ("+",".join("?" for _ in kinds)+") ORDER BY seq"
                for seq,kind,ts,obs,raw in db.execute(sql,(symbol,bound,*kinds)):
                    yield dict(seq=seq,kind=kind,exchange_ts=ts,observed_ts=obs,payload=json.loads(raw))
            def source_book(e):
                row=db.execute("SELECT exchange_ts,observed_ts,payload FROM events WHERE symbol=? AND kind='book' AND seq<? ORDER BY seq DESC LIMIT 1",(symbol,e["seq"])).fetchone()
                require(row and row[:2]==(e["exchange_ts"],e["observed_ts"]),"missing matching source book")
                age=e["observed_ts"]-e["exchange_ts"]
                require(0<=age<=max_gap,"stale or future source book")
                quote_ages.append(age)
                return json.loads(row[2])
            def check_fill(e,fill,side,requested,price):
                book=source_book(e)
                expected=simulate_fill(side,requested,book["buy"],book["sell"])
                require(fill==expected,"fill differs from source depth")
                require(number(fill["filled"])>0 and equal(price,fill["average_price"]),"invalid fill price or quantity")
                if model:
                    for leg in fill["fills"]:
                        require(aligned(leg["price"],model["tick"]),"off-tick fill price")
                        require(aligned(leg["quantity"],model["spec"]["quantity_step"]),"off-step fill quantity")
                slips.append(float(number(fill["slippage_points"])))
                return number(fill["filled"])
            latest={}
            seen=set()
            active=None
            model=None
            max_gap=5
            position=None
            pending=None
            legs=[]
            remaining=Decimal(0)
            risks={}
            used=set()
            net_total=Decimal(0)
            initial=None
            last_session_config=None
            ended=True
            for e in events((*SESSION_KINDS,*LEDGER_KINDS,"risk","feed_reset")):
                k,p=e["kind"],e["payload"]
                counts[k]+=1
                obs,ts=e["observed_ts"],e["exchange_ts"]
                require(math.isfinite(obs) and math.isfinite(ts) and 0<ts<=obs<=now,"invalid event timestamp")
                if k=="feed_reset":
                    if position:
                        issues.append("feed reset with unresolved exposure")
                    continue
                if k in SESSION_KINDS:
                    latest[k]=e
                    require(p.get("execution_enabled") is False,"unexpected execution authority")
                    if k=="paper_session_start":
                        require(ended and not position,"unclosed session or recovered exposure")
                        active=p["session_id"]
                        require(active not in seen,"duplicate session")
                        seen.add(active)
                        config=p["configuration_id"]
                        require(last_session_config is None or config==last_session_config,"configuration changed")
                        last_session_config=config
                        ended=False
                        max_gap=float(p["max_book_gap"])
                        require(0<max_gap<=5,"invalid maximum book gap")
                        model=p.get("execution_model")
                        if model:
                            spec=model["spec"]
                            require(all(number(spec[key])>0 for key in ("point_value","quantity_step","min_quantity","max_quantity")) and number(model["tick"])>0,"invalid paper contract assumptions")
                            require(number(model["initial"])>0 and number(model["entry_latency_seconds"])>=0 and number(model["exit_latency_seconds"])>=0,"invalid paper model assumptions")
                            require(initial is None or initial==number(model["initial"]),"initial equity changed")
                            initial=number(model["initial"])
                        else:
                            missing["session_contract_and_latency_metadata"]+=1
                    else:
                        require(active==p["session_id"] and not ended,"orphan supervisor event")
                        if k=="paper_session_status" or k=="paper_session_end":
                            require(p["open_position"] is bool(position),"supervisor position mismatch")
                        if k=="paper_session_end":
                            ended=True
                    continue
                require(active and not ended and "paper_supervisor_halt" not in latest,"paper event outside active unhalted session")
                ident=p["candidate_id"]
                if k=="risk":
                    require(ident not in risks and ident not in used,"duplicate risk attempt")
                    risks[ident]=(e,p)
                    if p.get("allowed") is False:
                        counts["risk_denied"]+=1
                    continue
                if k=="paper_entry":
                    require(not position and ident in risks,"overlap or missing risk approval")
                    risk_event,risk=risks.pop(ident)
                    require(ident not in used,"duplicate entry")
                    used.add(ident)
                    require(risk.get("allowed") is True and risk_event["observed_ts"]==obs and risk_event["exchange_ts"]==ts and equal(p["quantity"],risk["quantity"]) and equal(p["entry"],risk["entry_reference"]),"entry disagrees with risk approval")
                    require(p["side"] in ("BUY","SELL") and p.get("depth_required") is True,"entry is not a depth simulation")
                    remaining=number(p["quantity"])
                    require(number(p["point_value"])>0 and number(p["cost_per_unit"])>=0 and remaining>0,"invalid entry sizing or costs")
                    if model:
                        spec=model["spec"]
                        require(aligned(remaining,spec["quantity_step"]) and number(spec["min_quantity"])<=remaining<=number(spec["max_quantity"]) and equal(p["point_value"],spec["point_value"]),"entry contract size mismatch")
                    sign=1 if p["side"]=="BUY" else -1
                    loss=sign*(number(p["entry"])-number(p["stop"]))*number(p["point_value"])+number(p["cost_per_unit"])
                    reward=sign*(number(p["target"])-number(p["entry"]))*number(p["point_value"])-number(p["cost_per_unit"])
                    require(sign*(number(p["entry"])-number(p["stop"]))>0 and loss>0 and reward>=2*loss
                            and equal(remaining*loss,risk["estimated_loss"])
                            and float(remaining*loss)<=float(risk["risk_budget"])+1e-8,"risk sizing or reward/risk mismatch")
                    require(check_fill(e,p["entry_fill"],p["side"],remaining,p["entry"])==remaining,"incomplete entry")
                    require(number(p["entry_fill"]["slippage_points"])==0,"entry violates no-price-walk rule")
                    if model and all(key in p for key in ("entry_queued_ts","entry_ready_ts","candidate_observed_ts")):
                        queued,ready,candidate=(float(p[key]) for key in ("entry_queued_ts","entry_ready_ts","candidate_observed_ts"))
                        require(0<=queued-candidate<=5 and queued<=ready<=ts<=obs and obs-candidate<=5 and math.isclose(ready-queued,float(model["entry_latency_seconds"]),abs_tol=1e-6),"entry latency evidence invalid")
                        entry_waits.append(obs-queued)
                    else:
                        missing["entry_queue_timing"]+=1
                    require(p["ts"]==obs,"entry observation mismatch")
                    position=p
                    pending=None
                    legs=[]
                    continue
                require(position and ident==position["candidate_id"],"unmatched exit event")
                if k=="paper_exit_pending":
                    require(pending is None and p["reason"] in ("stop","target","timeout"),"invalid pending exit")
                    ready=float(p["exit_ready_ts"])
                    require(ready>=obs,"exit ready precedes trigger")
                    if model:
                        require(math.isclose(ready-obs,float(model["exit_latency_seconds"]),abs_tol=1e-6),"exit latency mismatch")
                    book=source_book(e)
                    sign=1 if position["side"]=="BUY" else -1
                    price=(max(number(l["price"]) for l in book["buy"] if number(l["size"])>0) if sign==1 else
                           min(number(l["price"]) for l in book["sell"] if number(l["size"])>0))
                    expected=("stop" if sign*(price-number(position["stop"]))<=0 else
                              "target" if sign*(price-number(position["target"]))>=0 else
                              "timeout" if obs-position["ts"]>=3600 else None)
                    require(p["reason"]==expected,"exit trigger disagrees with source book")
                    pending=(p["reason"],ready,obs)
                    continue
                require(k!="paper_management","managed offline ledger not supported")
                require(pending and ts>=pending[1],"exit filled before ready")
                prior=p["exit_legs"]
                require(len(prior)==len(legs)+1 and prior[:-1]==legs,"exit leg history changed")
                leg=prior[-1]
                side="SELL" if position["side"]=="BUY" else "BUY"
                filled=check_fill(e,leg["fill"],side,remaining,leg["price"])
                require(number(leg["quantity"])==filled and leg["ts"]==obs,"exit leg mismatch")
                cost=position["cost_per_unit"]
                if position.get("linear_fee_rate") is not None:
                    cost=estimate_linear_cost(entry=position["entry"],exit=leg["price"],point_value=position["point_value"],taker_rate=position["linear_fee_rate"],slippage_points=position["slippage_points"])["cost_per_unit"]
                require(equal(cost,leg["cost_per_unit"]),"exit cost mismatch")
                remaining-=filled
                require(remaining>=0 and number(p["remaining"])==remaining,"remaining quantity mismatch")
                legs=prior
                if k=="paper_partial_exit":
                    require(remaining>0 and p["last_fill_ts"]==ts,"invalid partial exit")
                    continue
                require(remaining==0 and p["reason"]==pending[0] and p["exit_fill"]==leg["fill"] and p["exit_ts"]==obs,"invalid final exit")
                require(all(p.get(key)==value for key,value in position.items()),"closed position entry data changed")
                total=number(position["quantity"])
                price=sum(number(l["quantity"])*number(l["price"]) for l in legs)/total
                cost=sum(number(l["quantity"])*number(l["cost_per_unit"]) for l in legs)/total
                gross=(price-number(position["entry"]))*(1 if position["side"]=="BUY" else -1)
                net_points=gross-cost/number(position["point_value"])
                net=net_points*number(position["point_value"])*total
                require(all(equal(p[key],value) for key,value in dict(exit=price,realized_cost_per_unit=cost,gross_points=gross,net_points=net_points,net=net).items()),"realized P&L mismatch")
                net_total+=net
                exit_waits.append(obs-pending[2])
                position=None
                pending=None
            recovered,closed,_=recover_paper_state(events(LEDGER_KINDS))
            require(bool(recovered)==bool(position) and len(closed)==counts["paper_exit"],"ledger recovery mismatch")
            require(not recovered or number(recovered.get("remaining",recovered["quantity"]))==remaining,"recovered quantity mismatch")
            state=session_summary(*(latest.get(k) for k in SESSION_KINDS),now)
            result["supervisor"]=state
            result["metrics"]=dict(realized_net_account_units=float(net_total),reconciled_equity=float(initial+net_total) if initial is not None else None,
                open_quantity=float(remaining) if position else 0,maximum_quote_age_seconds=max(quote_ages,default=None),
                max_simulated_entry_wait_seconds=max(entry_waits,default=None),max_simulated_exit_wait_seconds=max(exit_waits,default=None),
                max_snapshot_slippage_points=max(slips,default=None))
            if state["status"] in ("halted","heartbeat_stale"):
                issues.append(state["status"])
            if any(p.get("allowed") is True for _,p in risks.values()):
                missing["unmatched_allowed_risk"]+=1
            if state["status"] not in ("observing","stopped","halted","heartbeat_stale","not_supervised"):
                missing["supervisor_observation"]+=1
            if not seen:
                missing["supervised_session"]+=1
            if position:
                missing["unresolved_position"]+=1
            if counts["paper_exit"]<MIN_CLOSED:
                missing["minimum_closed_trades"]+=1
            if not counts["paper_partial_exit"]:
                missing["partial_exit_example"]+=1
            result["ledger_integrity_verified"]=True
    except (ValueError,KeyError,TypeError,ArithmeticError,sqlite3.Error,OSError,AttributeError) as exc:
        issues.append(str(exc))
    result["counts"]=dict(counts)
    result["missing_evidence"]=dict(missing)
    result["status"]="blocked" if issues else "waiting_for_evidence" if missing else "manual_review_eligible"
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",required=True)
    parser.add_argument("--symbol",default="XAUTUSD")
    args=parser.parse_args()
    print(json.dumps(review(args.db,args.symbol),indent=2,allow_nan=False))


if __name__=="__main__":
    main()
