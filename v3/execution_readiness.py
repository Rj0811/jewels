"""Read-only operational evidence monitor for the locked depth experiment.

This report is diagnostic only. It never changes strategies, paper or live
execution, order sizes, campaign state, or qualification thresholds.
"""
import argparse
from collections import Counter,defaultdict
from contextlib import closing
from pathlib import Path
from statistics import median
import json
import math
import time

import adaptive_shadow as shadow
import depth_research as dr
import depth_exit_replay as ex
import market_context as mc
import opportunity_review as review
from context_research import flags,validate_flags,ERRORS
from clock import market_time
from journal import writer_lease
from production_status import finite,read_object
from research_runner import write_json

MODE="depth_operational_readiness_v1"
REPORT="execution-readiness.json"
STALE=180
PLAN=dict(book_window_seconds=300,max_events_per_window=4000,min_valid_books=30,min_valid_fraction=.95,
    min_two_sided_full_fraction=.90,spread_multiplier=2.,spread_extra_ticks=2.,source_age_multiplier=2.,
    source_age_extra_seconds=.5,recent_days=7,min_recent_pairs=10,min_recent_days=2,
    stressed_mean_drop_r=.25,slippage_multiplier=2.,slippage_extra_ticks=1.,
    delay_multiplier=2.,delay_extra_seconds=1.,min_known_regime_fraction=.8,max_diagnostics=25)


def base(c,now):
    return dict(schema_version=1,mode=MODE,symbol=c["symbol"],configuration_id=c.get("configuration_id"),
        checked_at=now,plan=PLAN,live_trading_ready=False,paper_execution_ready=False,**flags())


def safe_path(c):
    root=dr.safe_paths(c);path=root/REPORT
    protected=[Path(str(c[k]["db"])+suffix) for k in ("recording","paper") if c.get(k)
        for suffix in ("","-wal","-shm","-journal")]
    for p in (path,root/"execution-readiness.writer-lock.sqlite"):
        if p.is_symlink() or any(p.resolve()==x.resolve() or (p.exists() and x.exists() and p.samefile(x)) for x in protected):
            raise ValueError("unsafe execution readiness output")
    return path


def p95(values):
    return sorted(values)[math.ceil(.95*len(values))-1] if values else None


def book_window(db,symbol,start,end,tick,plan):
    """Bounded adjacent receipt-time windows; every invalid book stays in denominator."""
    rows=db.execute("SELECT seq,kind,exchange_ts,observed_ts,payload FROM events "
        "WHERE symbol=? AND observed_ts>? AND observed_ts<=? AND kind IN ('book','quote','feed_reset') "
        "ORDER BY observed_ts,seq LIMIT ?",(symbol,start,end,PLAN["max_events_per_window"]+1)).fetchall()
    overflow=len(rows)>PLAN["max_events_per_window"];rows=rows[:PLAN["max_events_per_window"]]
    invalid=Counter();spreads=[];ages=[];slip=[];times=[];full=0;books=0;prev=None
    gap=plan["max_gap_seconds"];step=ex.dec(plan["quantity_step"]);qty=ex.dec(plan["quantity"])
    for seq,kind,ets,ts,raw in rows:
        if kind!="book":
            invalid[kind]+=1;prev=None;continue
        books+=1
        try:
            p=json.loads(raw);source=p.get("source_exchange_ts",ets)
            if (not all(finite(v) for v in (ets,ts,source)) or not 0<=ts-ets<=gap
                    or market_time(source,ts)["effective_ts"]!=ets):
                raise ValueError("invalid clock")
            if prev is not None and not (seq>prev[0] and ts>prev[1] and ets>prev[2] and source>prev[3]):
                raise ValueError("regressed depth clock")
            bid,ask=ex.book_values(p,tick,step)
            buy,bpx=ex.fill(p,"BUY",qty);sell,spx=ex.fill(p,"SELL",qty)
            if not all(finite(v) for v in (bid,ask,bpx,spx)) or not 0<bid<ask:
                raise ValueError("invalid depth prices")
            spread=(ask-bid)/tick;age=max(0.,ts-source)
            if not finite(spread) or not finite(age):raise ValueError("invalid depth metrics")
            times.append(ts);spreads.append(spread);ages.append(age)
            if buy==qty and sell==qty:
                full+=1;slip.append(max(bpx-ask,bid-spx)/tick)
            prev=(seq,ts,ets,source)
        except (ValueError,KeyError,TypeError,ArithmeticError,AttributeError):
            invalid["invalid_book"]+=1
    valid=len(times);gaps=[b-a for a,b in zip([start]+times,times+[end])]
    ratio=valid/books if books else None;full_ratio=full/valid if valid else None
    usable=(not overflow and valid>=PLAN["min_valid_books"] and ratio>=PLAN["min_valid_fraction"]
        and max(gaps)<=gap and invalid["feed_reset"]==0 and invalid["quote"]==0)
    return dict(start=start,end=end,books=books,valid_books=valid,invalid=dict(invalid),
        overflow=overflow,valid_fraction=ratio,two_sided_full_fraction=full_ratio,
        max_gap_seconds=max(gaps),last_valid_book_ts=times[-1] if times else None,
        median_spread_ticks=median(spreads) if spreads else None,p95_source_age_seconds=p95(ages),
        p95_two_sided_slippage_ticks=p95(slip),usable=usable)


def worsened(current,reference,multiplier,extra):
    return current is not None and reference is not None and current>max(reference*multiplier,reference+extra)+1e-9


def liquidity(db,c,now,plan):
    span=PLAN["book_window_seconds"];tick=c["recording"]["tick"]
    previous=book_window(db,c["symbol"],now-2*span,now-span,tick,plan)
    current=book_window(db,c["symbol"],now-span,now,tick,plan)
    gates=dict(recent_book_coverage=current["usable"],comparison_book_coverage=previous["usable"],
        current_two_sided_depth=current["usable"] and current["two_sided_full_fraction"]>=PLAN["min_two_sided_full_fraction"])
    comparable=current["usable"] and previous["usable"]
    gates["spread_not_deteriorated"]=not worsened(current["median_spread_ticks"],previous["median_spread_ticks"],
        PLAN["spread_multiplier"],PLAN["spread_extra_ticks"]) if comparable else None
    gates["source_age_not_deteriorated"]=not worsened(current["p95_source_age_seconds"],previous["p95_source_age_seconds"],
        PLAN["source_age_multiplier"],PLAN["source_age_extra_seconds"]) if comparable else None
    full_comparable=comparable and current["p95_two_sided_slippage_ticks"] is not None and previous["p95_two_sided_slippage_ticks"] is not None
    gates["snapshot_slippage_not_deteriorated"]=not worsened(current["p95_two_sided_slippage_ticks"],previous["p95_two_sided_slippage_ticks"],
        PLAN["slippage_multiplier"],PLAN["slippage_extra_ticks"]) if full_comparable else None
    return dict(previous=previous,current=current,gates=gates)


def group_rows(s,rows):
    by_seq={r["seq"]:r["candidate"] for r in s["collector"]["rows"]}
    groups=defaultdict(list);contexts={}
    for r in rows:
        p=by_seq[r["seq"]]
        try:ctx=mc.candidate_context(p,r["ts"])
        except (ValueError,KeyError,TypeError,AttributeError):ctx=None
        regime=(ctx or {}).get("regime","unknown")
        contexts[r["seq"]]=regime;groups[regime].append(r)
    return groups,contexts


def diagnostic(r,policy,regime):
    m=r["depth"][policy];f=r["depth"][dr.BASELINE];q=r["quote"]["outcomes"][policy]
    labels=[]
    if m["entry_quantity"]<m["requested_quantity"]:labels.append("entry_not_fully_filled")
    if m["remaining_quantity"]>0 or f["remaining_quantity"]>0:labels.append("modeled_unresolved_exposure")
    if m["partial_lot_compatible"] is False:labels.append("incompatible_partial_lot")
    if m["status"] in ex.COMPLETE and m["net_r"]<=0:labels.append("modeled_nonpositive_return")
    if q["status"] in ex.COMPLETE and q["net_r"]>0:
        if m["status"] not in ex.COMPLETE:labels.append("quote_positive_depth_unresolved")
        elif m["net_r"]<=0:labels.append("quote_positive_depth_nonpositive")
    if m["status"] in ex.COMPLETE and f["status"] in ex.COMPLETE and m["net_r"]<f["net_r"]:labels.append("managed_underperformed_fixed")
    return dict(seq=r["seq"],observed_ts=r["ts"],regime=regime,model=r["quote"]["model"],side=r["quote"]["side"],
        quote_status=q["status"],managed_status=m["status"],fixed_status=f["status"],reason=m["reason"],
        fixed_reason=f["reason"],entry_quantity=m["entry_quantity"],requested_quantity=m["requested_quantity"],
        managed_remaining=m["remaining_quantity"],fixed_remaining=f["remaining_quantity"],managed_r=m["net_r"],
        fixed_r=f["net_r"],quote_r=q["net_r"],entry_slippage_points=m["entry_slippage_points"],
        exit_slippage_points_requested=m["exit_slippage_points"],max_exit_delay_seconds=m["max_exit_delay_seconds"],observations=labels)


def performance(s,tick,now):
    w=s["collector"];policy=s["selected_policy"];cost=w["contract"]["cost_points"]
    # Calendar window ends at the time the evidence was actually evaluated,
    # never at the last convenient signal. Finalized cohort stays frozen.
    end=min(now,w["contract"]["end"],w["checked_at"])
    start=max(w["contract"]["start"],end-PLAN["recent_days"]*86400)
    rows=[r for r in s["rows"] if start<=r["ts"]<end]
    metrics=dr.summarize(rows,policy,cost)
    reference=dr.summarize(s["review"]["rows"],policy,cost)
    all_metrics=dr.summarize(s["rows"],policy,cost)
    groups,contexts=group_rows(s,rows)
    known=sum(len(v) for k,v in groups.items() if k!="unknown")
    regime_fraction=known/len(rows) if rows else None
    sample=metrics["complete_pairs"]>=PLAN["min_recent_pairs"] and metrics["days"]>=PLAN["min_recent_days"]
    candidate_sample=len(rows)>=PLAN["min_recent_pairs"]
    gates=dict(recent_candidate_sample=candidate_sample,recent_pair_sample=sample,known_regime_coverage=regime_fraction>=PLAN["min_known_regime_fraction"] if regime_fraction is not None else None,
        no_unresolved_exposure=all_metrics["unresolved_exposure"]==0 and all_metrics["fixed_unresolved_exposure"]==0,
        recent_full_entry=metrics["full_entry_fraction"]>=dr.PLAN["min_full_entry_fraction"] if candidate_sample else None,
        recent_unresolved=metrics["unresolved_fraction"]<=dr.PLAN["max_unresolved"] if candidate_sample else None,
        recent_positive_stressed=metrics["managed_stressed_mean_r"]>0 if sample else None,
        recent_stressed_improvement=metrics["stressed_delta_r"]>=dr.PLAN["min_stressed_delta_r"] if sample else None,
        stressed_return_not_degraded=metrics["managed_stressed_mean_r"]>=reference["managed_stressed_mean_r"]-PLAN["stressed_mean_drop_r"] if sample else None)
    for name,key in (("entry_slippage","mean_entry_slippage_points"),("exit_slippage","mean_exit_slippage_points_requested"),("exit_delay","mean_max_exit_delay_seconds")):
        extra=PLAN["delay_extra_seconds"] if name=="exit_delay" else PLAN["slippage_extra_ticks"]*tick
        mult=PLAN["delay_multiplier"] if name=="exit_delay" else PLAN["slippage_multiplier"]
        a,b=metrics[key],reference[key]
        gates[name+"_not_degraded"]=not worsened(a,b,mult,extra) if sample and a is not None and b is not None else None
    # Descriptive subgroup statistics, not policy selection or qualification.
    regimes={k:dr.summarize(v,policy,cost) for k,v in sorted(groups.items())}
    diagnostics=[diagnostic(r,policy,contexts[r["seq"]]) for r in reversed(rows)]
    counts=Counter(label for d in diagnostics for label in d["observations"])
    return dict(start=start,end=end,recent=metrics,reference=reference,all_campaign=all_metrics,
        known_regime_fraction=regime_fraction,regimes=regimes,observation_counts=dict(counts),
        diagnostics=[d for d in diagnostics if d["observations"]][:PLAN["max_diagnostics"]],gates=gates)


def classify(gates,forward_status):
    failures=[k for k,v in gates.items() if v is False and k not in ("recent_candidate_sample","recent_pair_sample","known_regime_coverage","campaign_finalized")]
    if failures:return "attention"
    if forward_status=="completed_rejected":return "attention"
    if forward_status!=dr.FORWARD_PASS or any(v is not True for v in gates.values()):return "collecting_evidence"
    return "research_observations_passed"


def evaluate(c,now):
    r=base(c,now);root=Path(c["work_dir"]);path=root/dr.STATE
    if not path.exists() and not path.is_symlink():
        d=dr.read_report(root,c["symbol"]);status=(d["review"] or {}).get("status","missing")
        return dict(r,status="attention" if status in ("unavailable","depth_review_rejected") else "waiting_for_depth_forward" if status==dr.PASS else "waiting_for_depth_review",
            forward_status="not_started",alerts=["depth_review_"+status] if status in ("unavailable","depth_review_rejected") else [],gates={},market=None,performance=None)
    s=dr.validate_forward(read_object(path,max_bytes=dr.MAX_BYTES),c["symbol"]);w=s["collector"];k=w["contract"]
    shadow.ensure_settings(w,c)
    projection=dr.forward_projection(s);status=projection["status"]
    if now<w["checked_at"]:raise ValueError("execution readiness clock precedes evidence")
    with closing(shadow.source_connection(c)) as db:
        db.execute("BEGIN")
        # A running recorder may append after the watchdog captured now.
        # Use the transaction-pinned as-of prefix, not that newer suffix.
        h=db.execute("SELECT seq,observed_ts FROM events WHERE symbol=? AND observed_ts<=? ORDER BY seq DESC LIMIT 1",
                     (c["symbol"],now)).fetchone()
        head,head_ts=h if h else (0,None);shadow.source_now(now,head_ts)
        prior=s["review"]["position_campaign"]["collector"];pk=prior["contract"]
        if head<w["cursor"] or any(shadow.fingerprint(db,c["symbol"],seq)!=fp for seq,fp in
            ((k["start_seq"],k["start_fingerprint"]),(w["cursor"],w["cursor_fingerprint"]),
             (pk["start_seq"],pk["start_fingerprint"]),(prior["cursor"],prior["cursor_fingerprint"]))):
            raise ValueError("depth source checkpoint changed")
        market=liquidity(db,c,now,s["review"]["execution_plan"])
    perf=performance(s,c["recording"]["tick"],now)
    gates=dict(campaign_finalized=w["finalized"],campaign_accepted=status==dr.FORWARD_PASS if w["finalized"] else None,
        campaign_evidence_fresh=now-w["checked_at"]<=(dr.MAX_AGE if w["finalized"] else STALE),
        **market["gates"],**perf["gates"])
    alerts=[key for key,v in gates.items() if v is False and key!="campaign_finalized"]
    return dict(r,status=classify(gates,status),forward_status=status,campaign_id=s["campaign_id"],selected_policy=s["selected_policy"],
        source_cursor=w["cursor"],observed_source_head=head,campaign_checked_at=w["checked_at"],alerts=alerts,gates=gates,market=market,performance=perf)


def check(c,*,now=None):
    now=time.time() if now is None else now
    if not finite(now) or now<=0:raise ValueError("invalid monitor clock")
    path=safe_path(c)
    with writer_lease(path.parent/"execution-readiness"):
        if path.exists():
            previous=validate_report(read_object(path),c["symbol"])
            if now<previous["checked_at"]:raise ValueError("execution readiness clock regressed")
        try:r=evaluate(c,now)
        except ERRORS:
            # Replace any earlier passing observation on source/artifact failure.
            r=dict(base(c,now),status="attention",forward_status="unavailable",alerts=["source_or_depth_evidence_unavailable"],gates={},market=None,performance=None)
        write_json(path,validate_report(r,c["symbol"]))
        return r


def validate_report(r,symbol):
    validate_flags(r,symbol,MODE)
    if (r["plan"]!=PLAN or r["live_trading_ready"] is not False or r["paper_execution_ready"] is not False
        or not finite(r["checked_at"]) or r["checked_at"]<=0 or not isinstance(r["alerts"],list)
        or any(not isinstance(a,str) for a in r["alerts"]) or not isinstance(r["gates"],dict)
        or any(v is not None and type(v)!=bool for v in r["gates"].values())
        or r["status"] not in ("attention","collecting_evidence","research_observations_passed","waiting_for_depth_review","waiting_for_depth_forward")):
        raise ValueError("invalid execution readiness report")
    if r["market"] is not None:
        expected=dict(**r["market"]["gates"],**r["performance"]["gates"])
        required={"campaign_finalized","campaign_accepted","campaign_evidence_fresh"}
        if (set(r["gates"])!=set(expected)|required
            or any(r["gates"][k]!=v for k,v in expected.items())
            or classify(r["gates"],r["forward_status"])!=r["status"]):
            raise ValueError("inconsistent readiness diagnostics")
    elif r["status"] in ("research_observations_passed","collecting_evidence"):
        raise ValueError("missing readiness evidence")
    return r


def read_report(directory,symbol,configuration_id=None,*,now=None):
    now=time.time() if now is None else now
    out=dict(status="not_configured" if directory is None else "missing",live_trading_ready=False,paper_execution_ready=False,**flags())
    if directory is None:return out
    path=Path(directory)/REPORT
    if not path.exists() and not path.is_symlink():return out
    try:r=validate_report(read_object(path),symbol)
    except ERRORS:return dict(out,status="unavailable")
    if configuration_id is not None and r["configuration_id"]!=configuration_id:return dict(out,status="configuration_mismatch")
    if not 0<=now-r["checked_at"]<=STALE:return dict(out,status="stale",checked_at=r["checked_at"])
    return r


def main():
    from automation_config import load
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--config",required=True)
    g=p.add_mutually_exclusive_group(required=True)
    for cmd in ("check","status","watch"):g.add_argument("--"+cmd,action="store_true")
    a=p.parse_args()
    try:
        while True:
            c=load(a.config);r=read_report(c["work_dir"],c["symbol"],c["configuration_id"]) if a.status else check(c)
            print(json.dumps(r,allow_nan=False),flush=True)
            if not a.watch:return
            time.sleep(60)
    except KeyboardInterrupt:return
    except ERRORS as exc:p.error(str(exc))


if __name__=="__main__":main()
