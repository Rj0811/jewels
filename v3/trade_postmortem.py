"""Daily/weekly signal and reconciled paper-execution diagnostics, never order authority."""
import argparse
from collections import Counter,defaultdict
from contextlib import closing
from datetime import datetime,date,timedelta
import json
from pathlib import Path
from statistics import mean
import sqlite3
import time

import adaptive_shadow as shadow
import market_context as mc
import opportunity_review as op
import paper_execution_review as ledger
from context_research import flags,validate_flags,ERRORS
from clock import market_time
from journal import writer_lease
from production_status import finite,read_object
from research_runner import write_json
from signal_analytics import _quote,HORIZON,MAX_GAP

MODE="trade_postmortem_v1";REPORT="trade-postmortem.json";DAYS="trade-postmortem-days"
MAX_BYTES=8*1024*1024
MAX_CANDIDATES=2000;MAX_PATH_EVENTS=10000;MAX_DETAILS=100;MAX_LEDGER_EVENTS=100000
COMPLETE={"target","stop","timeout"}


def bounds(now,day=None):
    today=datetime.fromtimestamp(now,op.IST).date()
    mature=today-timedelta(days=1)
    if now<op.midnight(today.isoformat())+op.PURGE_SECONDS:mature-=timedelta(days=1)
    day=mature if day is None else date.fromisoformat(day)
    if day>mature:raise ValueError("requested day has not matured")
    return day.isoformat(),op.midnight((day-timedelta(days=6)).isoformat()),op.midnight(day.isoformat()),op.midnight(day.isoformat())+86400


def base(c,now,day):
    d,start,daily,end=bounds(now,day)
    return dict(schema_version=1,mode=MODE,symbol=c["symbol"],configuration_id=c.get("configuration_id"),
        checked_at=now,date=d,timezone="IST",start=start,daily_start=daily,end=end,as_of=end+op.PURGE_SECONDS,
        paper_configured=bool(c.get("paper")),live_trading_ready=False,**flags())


def candidate_id(p):return f'{p["model"]}:{p["side"]}:{p["trigger_ts"]}'


def prefix(db,symbol,cutoff):
    row=db.execute("SELECT seq FROM events WHERE symbol=? AND observed_ts<=? ORDER BY seq DESC LIMIT 1",(symbol,cutoff)).fetchone()
    return row[0] if row else 0


def quote_path(db,symbol,seq,received,p,cost,cutoff,through):
    """Fixed absolute stop/target; first subsequent received quote, without depth fill."""
    if cost is None:return dict(status="unknown_cost",reason="missing recorded session cost",entry=None,entry_ts=None,exit_ts=None,
                                exit_price=None,net_points=None,mfe=None,mae=None)
    last=received;entry=entered=None;mfe=mae=0.;sign=1 if p["side"]=="BUY" else -1;stop,target=p["stop_reference"],p["target_reference"]
    def result(status,reason=None,price=None,ts=None):
        return dict(status=status,reason=reason,entry=entry,entry_ts=entered,exit_ts=ts,exit_price=price,
            net_points=sign*(price-entry)-cost if status in COMPLETE else None,mfe=mfe if entered is not None else None,mae=mae if entered is not None else None)
    for index,(kind,ets,ts,raw) in enumerate(db.execute("SELECT kind,exchange_ts,observed_ts,payload FROM events "
        "WHERE symbol=? AND seq>? AND seq<=? AND kind IN ('book','quote','feed_reset') ORDER BY seq",(symbol,seq,through)),1):
        if ts>min(cutoff,received+op.PURGE_SECONDS):break
        if index>MAX_PATH_EVENTS:return result("censored","path event cap")
        if kind=="feed_reset":return result("censored","feed reset")
        if ts==received and entered is None:continue
        if not finite(ts) or not finite(ets) or not 0<ts-last<=MAX_GAP or not 0<=ts-ets<=MAX_GAP:
            return result("censored","quote gap or clock regression")
        try:
            b=json.loads(raw)
            if kind=="book" and market_time(b.get("source_exchange_ts",ets),ts)["effective_ts"]!=ets:raise ValueError("clock")
            q=_quote(kind,ts,b)
            if not q["bid"]:raise ValueError("quote")
        except (ValueError,TypeError,KeyError,ArithmeticError):return result("censored","invalid quote or source clock")
        last=ts
        if entered is None:
            entry=q["ask"] if sign==1 else q["bid"]
            risk=sign*(entry-stop);reward=sign*(target-entry)
            if risk<=0 or reward<=0 or (reward-cost)/(risk+cost)<2:return result("invalid_entry","absolute levels or reward/risk changed")
            entered=ts
        price=q["bid"] if sign==1 else q["ask"];move=sign*(price-entry)
        mfe=max(mfe,move);mae=max(mae,-move)
        reason="timeout" if ts>entered+HORIZON else "stop" if sign*(price-stop)<=0 else "target" if sign*(price-target)>=0 else "timeout" if ts>=entered+HORIZON else None
        if reason:return result(reason,price=price,ts=ts)
    return result("censored","insufficient forward observations")


def session_cost(db,symbol,seq,through):
    r=db.execute("SELECT kind,payload FROM events WHERE symbol=? AND seq<=? AND seq<=? AND kind IN ('paper_session_start','paper_session_end') ORDER BY seq DESC LIMIT 1",
        (symbol,seq,through)).fetchone()
    if not r or r[0]!="paper_session_start":return None
    try:
        spec=json.loads(r[1])["execution_model"]["spec"];v=spec["cost_per_unit"]/spec["point_value"]
        return v if finite(v) and v>=0 else None
    except (ValueError,KeyError,TypeError,ArithmeticError):return None


def ledger_events(db,symbol,through):
    out=defaultdict(lambda:defaultdict(list))
    for index,(seq,k,ts,raw) in enumerate(db.execute("SELECT seq,kind,observed_ts,payload FROM events WHERE symbol=? AND seq<=? AND kind IN ('risk','paper_entry','paper_exit','paper_exit_pending','paper_partial_exit') ORDER BY seq",(symbol,through)),1):
        if index>MAX_LEDGER_EVENTS:raise ValueError("paper ledger event capacity exceeded")
        p=json.loads(raw);out[p["candidate_id"]][k].append((seq,ts,p))
    return out


def regime(p,ts,kind):
    if kind=="structure_candidate":
        try:return (mc.candidate_context(p,ts) or {}).get("regime","unknown")
        except (ValueError,TypeError,KeyError,AttributeError):return "unknown"
    v=op.context(p).get("regime","unknown")
    return v if v in mc.REGIMES else "unknown"


def paper_match(p,seq,ts,events,ambiguous,cost,integrity):
    result=dict(status="unattempted_unknown",risk_reason=None,entry=None,entry_ts=None,exit=None,exit_ts=None,
        net_points=None,net_account_units=None,quantity=None,exit_reason=None,entry_slippage_points=None,
        exit_slippage_points=None,entry_delay_seconds=None,exit_delay_seconds=None,calibration_eligible=False,
        entry_seq=None,exit_seq=None,excursion=None)
    if not integrity:return dict(result,status="ledger_unverified")
    if ambiguous:return dict(result,status="ambiguous_candidate")
    risks=events.get("risk",[]);entries=events.get("paper_entry",[]);exits=events.get("paper_exit",[])
    if not risks:return result
    if len(risks)!=1 or len(entries)>1 or len(exits)>1:return dict(result,status="ambiguous_ledger")
    rs,rt,r=risks[0]
    if not seq<rs or not ts<=rt<=p["observed_ts"]+MAX_GAP:return dict(result,status="unmatched_risk")
    result["risk_reason"]=r.get("reason")
    if r.get("allowed") is False:return dict(result,status="risk_denied")
    if r.get("allowed") is not True:return dict(result,status="unmatched_risk")
    if not entries:return dict(result,status="approved_without_entry")
    es,et,e=entries[0]
    if not rs<es or not rt==et or e["side"]!=p["side"] or e["stop"]!=p["stop_reference"] or e["target"]!=p["target_reference"]:
        return dict(result,status="entry_mismatch")
    timing=e.get("candidate_observed_ts")==p["observed_ts"] and all(finite(e.get(k)) for k in ("entry_queued_ts","entry_ready_ts"))
    same_cost=cost is not None and e.get("linear_fee_rate") is None and ledger.equal(e["cost_per_unit"]/e["point_value"],cost)
    result.update(status="open_at_cutoff",entry=e["entry"],entry_ts=et,quantity=e["quantity"],
        entry_slippage_points=float(e["entry_fill"]["slippage_points"]),entry_delay_seconds=et-p["observed_ts"],entry_seq=es)
    if not exits:return result
    xs,xt,x=exits[0]
    if not es<xs or xt<et:return dict(result,status="exit_mismatch")
    legs=x["exit_legs"];slip=sum(float(l["quantity"])*float(l["fill"]["slippage_points"]) for l in legs)/e["quantity"]
    pending=events.get("paper_exit_pending",[])
    result.update(status="closed",exit=x["exit"],exit_ts=xt,net_points=x["net_points"],net_account_units=x["net"],
        exit_reason=x["reason"],exit_slippage_points=slip,exit_delay_seconds=xt-pending[0][1] if len(pending)==1 else None,
        calibration_eligible=bool(timing and same_cost),exit_seq=xs)
    return result


def actual_path(db,symbol,side,paper):
    """Top-of-book price excursions on the actual simulated holding interval.
    Partial-exit exposure is not reconstructed as marked portfolio P&L.
    """
    sign=1 if side=="BUY" else -1;start=paper["entry_ts"];end=paper["exit_ts"]
    def result(status,mfe=None,mae=None):
        return dict(status=status,mfe_points=mfe,mae_points=mae,
            gross_exit_move_points=sign*(paper["exit"]-paper["entry"]) if status=="complete" else None,
            peak_to_weighted_exit_points=max(0.,mfe-sign*(paper["exit"]-paper["entry"])) if status=="complete" else None)
    first=db.execute("SELECT seq,exchange_ts,observed_ts,payload FROM events WHERE symbol=? AND kind='book' AND seq<? ORDER BY seq DESC LIMIT 1",(symbol,paper["entry_seq"])).fetchone()
    if not first or first[2]!=start:return result("missing_entry_book")
    last=None;mfe=mae=0.
    for index,(k,ets,ts,raw) in enumerate(db.execute("SELECT kind,exchange_ts,observed_ts,payload FROM events WHERE symbol=? AND seq>=? AND seq<? AND kind IN ('book','quote','feed_reset') ORDER BY seq",
        (symbol,first[0],paper["exit_seq"])),1):
        if index>MAX_PATH_EVENTS:return result("path_event_cap")
        if k!="book" or not finite(ts) or not finite(ets) or not 0<=ts-ets<=MAX_GAP or (last is not None and not 0<ts-last<=MAX_GAP):
            return result("interrupted_book_path")
        try:
            b=json.loads(raw);q=_quote(k,ts,b)
            if not q["bid"] or market_time(b.get("source_exchange_ts",ets),ts)["effective_ts"]!=ets:raise ValueError("clock")
        except (ValueError,TypeError,KeyError,ArithmeticError):return result("invalid_book")
        mark=q["bid"] if sign==1 else q["ask"];move=sign*(mark-paper["entry"])
        mfe=max(mfe,move);mae=max(mae,-move);last=ts
    if last!=end:return result("missing_exit_book")
    return result("complete",mfe,mae)


def observations(q,paper):
    labels=[]
    if q["status"]=="censored":labels.append("counterfactual_censored")
    if q["status"]=="invalid_entry":labels.append("reference_entry_invalid")
    if paper is None:
        if q["status"] in COMPLETE and q["net_points"]>0:labels.append("research_positive_only")
        return labels
    status=paper["status"]
    if status!="closed":labels.append(status)
    if status in ("risk_denied","unattempted_unknown") and q["status"] in COMPLETE and q["net_points"]>0:
        labels.append("positive_reference_risk_denied" if status=="risk_denied" else "positive_reference_no_recorded_attempt")
    if status=="closed":
        if paper["net_points"]<=0:
            labels.append("paper_nonpositive")
            if (paper.get("excursion") or {}).get("status")=="complete" and paper["excursion"]["mfe_points"]>0:
                labels.append("paper_nonpositive_after_favorable_quote_move")
        if not paper["calibration_eligible"]:labels.append("timing_or_cost_not_verified")
        if paper["calibration_eligible"] and q["status"] in COMPLETE:
            if paper["net_points"]<q["net_points"]:labels.append("paper_underperformed_reference")
            if q["net_points"]>0>=paper["net_points"]:labels.append("positive_reference_paper_nonpositive")
            if q["status"]!=paper["exit_reason"]:labels.append("exit_reason_changed")
    return labels


def summarize(rows):
    unique=[r for r in rows if "duplicate_recorded_identity" not in r["observations"]]
    q=[r for r in unique if r["reference"]["status"] in COMPLETE]
    closed=[r for r in unique if (r["paper"] or {}).get("status")=="closed"]
    paired=[r for r in closed if r["paper"]["calibration_eligible"] and r["reference"]["status"] in COMPLETE]
    excursions=[r["paper"]["excursion"] for r in closed if (r["paper"].get("excursion") or {}).get("status")=="complete"]
    # These are per-candidate descriptive outcomes, not portfolio returns.
    return dict(candidates=len(rows),unique_candidates=len(unique),duplicate_identity_records=len(rows)-len(unique),reference_complete=len(q),reference_positive=sum(r["reference"]["net_points"]>0 for r in q),
        reference_mean_points=mean(r["reference"]["net_points"] for r in q) if q else None,
        paper_closed=len(closed),paper_positive=sum(r["paper"]["net_points"]>0 for r in closed),
        paper_mean_points=mean(r["paper"]["net_points"] for r in closed) if closed else None,
        complete_paper_excursions=len(excursions),
        mean_paper_mfe_points=mean(x["mfe_points"] for x in excursions) if excursions else None,
        mean_paper_mae_points=mean(x["mae_points"] for x in excursions) if excursions else None,
        mean_peak_to_weighted_exit_points=mean(x["peak_to_weighted_exit_points"] for x in excursions) if excursions else None,
        comparable_pairs=len(paired),mean_paper_minus_reference_points=mean(r["paper"]["net_points"]-r["reference"]["net_points"] for r in paired) if paired else None,
        mean_adverse_entry_difference_points=mean((r["paper"]["entry"]-r["reference"]["entry"])*(1 if r["side"]=="BUY" else -1) for r in paired) if paired else None,
        mean_adverse_exit_difference_points=mean((r["reference"]["exit_price"]-r["paper"]["exit"])*(1 if r["side"]=="BUY" else -1) for r in paired) if paired else None,
        paper_statuses=dict(Counter(r["paper"]["status"] for r in rows if r["paper"] is not None)),
        risk_denials=dict(Counter(r["paper"]["risk_reason"] or "unknown" for r in rows if (r["paper"] or {}).get("status")=="risk_denied")),
        observations=dict(Counter(x for r in rows for x in r["observations"])))


def analyze(c,kind,r):
    info=c[kind];symbol=c["symbol"];path=info["db"];paper=kind=="paper"
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("BEGIN");through=prefix(db,symbol,r["as_of"])
        integrity=None;recon=None;ledgers={}
        if paper:
            recon=ledger.review(path,symbol,now=r["as_of"],connection=db,through_seq=through)
            integrity=recon["ledger_integrity_verified"]
            if integrity:ledgers=ledger_events(db,symbol,through)
        event_kinds=("candidate",) if paper else ("candidate","structure_candidate")
        source=db.execute("SELECT seq,kind,observed_ts,payload FROM events WHERE symbol=? AND seq<=? AND observed_ts>=? AND observed_ts<? "
            "AND kind IN ("+",".join("?" for _ in event_kinds)+") ORDER BY seq LIMIT ?",(symbol,through,r["start"],r["end"],*event_kinds,MAX_CANDIDATES+1)).fetchall()
        if len(source)>MAX_CANDIDATES:raise ValueError("candidate capacity exceeded")
        parsed=[];counts=Counter()
        for seq,k,ts,raw in source:
            p=json.loads(raw)
            if not op.valid_candidate(p,ts) or not finite(ts):raise ValueError("invalid recorded candidate")
            ident=candidate_id(p);counts[(k,ident)]+=1;parsed.append((seq,k,ts,p,ident))
        # Only unique candidates inside the cohort can be used. Detect duplicate
        # paper identities earlier in the same journal, not only within the week.
        if paper and integrity and parsed:
            wanted={x[4] for x in parsed};prior=Counter()
            for raw, in db.execute("SELECT payload FROM events WHERE symbol=? AND kind='candidate' AND seq<=? AND (observed_ts<? OR observed_ts>=?)",(symbol,through,r["start"],r["end"])):
                ident=candidate_id(json.loads(raw))
                if ident in wanted:prior[ident]+=1
            for ident,n in prior.items():counts[("candidate",ident)]+=n
        rows=[];matched=set()
        for seq,k,ts,p,ident in parsed:
            cost=session_cost(db,symbol,seq,through) if paper else info["cost_points"]
            q=quote_path(db,symbol,seq,ts,p,cost,r["as_of"],through)
            ambiguous=counts[(k,ident)]!=1
            m=paper_match(p,seq,ts,ledgers.get(ident,{}),ambiguous,cost,integrity) if paper else None
            if m and m["status"]=="closed":m["excursion"]=actual_path(db,symbol,p["side"],m)
            if m and m["status"] in ("closed","open_at_cutoff","risk_denied","approved_without_entry"):matched.add(ident)
            labels=observations(q,m)
            if ambiguous:labels.append("duplicate_recorded_identity")
            rows.append(dict(seq=seq,observed_ts=ts,origin=k,model=p["model"],side=p["side"],regime=regime(p,ts,k),
                reference=q,paper=m,observations=labels))
        daily=[a for a in rows if a["observed_ts"]>=r["daily_start"]]
        groups=defaultdict(list)
        for a in rows:groups[a["origin"]+":"+a["model"]+":"+a["regime"]].append(a)
        unlinked=None
        if paper and integrity:
            # Count only entries/risks observed in the cohort, not all history.
            unlinked=sum(ident not in matched and any(r["start"]<=x[1]<r["end"] for x in e.get("paper_entry",[])) for ident,e in ledgers.items())
        return dict(status="available" if rows else "no_recorded_candidates",through_seq=through,checkpoint=shadow.fingerprint(db,symbol,through),
            ledger_integrity_verified=integrity,ledger_status=recon["status"] if recon else None,
            ledger_issues=recon["issues"] if recon else [],unlinked_paper_entries=unlinked,daily=summarize(daily),weekly=summarize(rows),
            groups={k:summarize(v) for k,v in sorted(groups.items())},
            details=[a for a in reversed(rows) if a["observations"]][:MAX_DETAILS])


def validate(r,symbol):
    validate_flags(r,symbol,MODE)
    d,lo,mid,hi=bounds(r["checked_at"],r["date"])
    if (r["live_trading_ready"] is not False or r["timezone"]!="IST" or r["start"]!=lo or r["daily_start"]!=mid or r["end"]!=hi or r["as_of"]!=hi+op.PURGE_SECONDS
        or r["status"] not in ("available","attention") or type(r["paper_configured"]) is not bool or set(r["sources"])-{"paper","recording"}):
        raise ValueError("invalid trade postmortem report")
    return r


def safe_path(c):
    root=Path(c["work_dir"])
    if root.is_symlink():raise ValueError("unsafe postmortem root")
    root.mkdir(parents=True,exist_ok=True)
    protected=[Path(str(c[k]["db"])+suffix) for k in ("recording","paper") if c.get(k) for suffix in ("","-wal","-shm","-journal")]
    for p in (root/REPORT,root/DAYS,root/"trade-postmortem.writer-lock.sqlite"):
        if p.is_symlink() or any(p.resolve()==j.resolve() or (p.exists() and j.exists() and p.samefile(j)) for j in protected):
            raise ValueError("unsafe postmortem output")
    return root/REPORT


def check(c,*,now=None,day=None,once=False):
    now=time.time() if now is None else now
    if not finite(now) or now<=0:raise ValueError("invalid report time")
    r=base(c,now,day);path=safe_path(c)
    with writer_lease(path.parent/"trade-postmortem"):
        folder=path.parent/DAYS;folder.mkdir(exist_ok=True)
        archived=folder/(r["date"]+".json")
        protected=[Path(str(c[k]["db"])+suffix) for k in ("recording","paper") if c.get(k) for suffix in ("","-wal","-shm","-journal")]
        if archived.is_symlink() or any(archived.resolve()==j.resolve() or (archived.exists() and j.exists() and archived.samefile(j)) for j in protected):
            raise ValueError("unsafe dated postmortem output")
        if path.exists():
            old=validate(read_object(path,max_bytes=MAX_BYTES),c["symbol"])
            if once and old["date"]==r["date"] and old["configuration_id"]==r["configuration_id"] and old["status"]=="available":return old
            if old["checked_at"]>now:raise ValueError("report clock regressed")
        sources={};alerts=[]
        for k in ("recording","paper"):
            if not c.get(k):continue
            try:
                sources[k]=analyze(c,k,r)
                if k=="paper" and (not sources[k]["ledger_integrity_verified"] or sources[k]["ledger_issues"]):
                    alerts.append("paper_ledger_needs_review")
            except ERRORS:
                sources[k]=dict(status="unavailable");alerts.append(k+"_source_unavailable")
        result=validate(dict(r,status="attention" if alerts else "available",sources=sources,alerts=alerts),c["symbol"])
        if len(json.dumps(result,indent=2,allow_nan=False).encode())+1>MAX_BYTES:raise ValueError("postmortem report too large")
        write_json(archived,result)
        if result["date"]==bounds(now)[0]:write_json(path,result)
        return result


def read_report(directory,symbol,configuration_id=None,*,now=None):
    default=dict(status="not_configured" if directory is None else "missing",live_trading_ready=False,**flags())
    if directory is None:return default
    path=Path(directory)/REPORT
    if not path.exists() and not path.is_symlink():return default
    try:r=validate(read_object(path,max_bytes=MAX_BYTES),symbol)
    except ERRORS:return dict(default,status="unavailable")
    if configuration_id is not None and r["configuration_id"]!=configuration_id:return dict(default,status="configuration_mismatch")
    now=time.time() if now is None else now
    if now<r["checked_at"] or r["date"]!=bounds(now)[0]:return dict(default,status="stale",date=r["date"],checked_at=r["checked_at"])
    return r


def main():
    from automation_config import load
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--config",required=True)
    g=p.add_mutually_exclusive_group(required=True);g.add_argument("--check",action="store_true");g.add_argument("--status",action="store_true")
    p.add_argument("--date",help="Mature completed IST day; report covers seven days ending on date")
    a=p.parse_args()
    if a.status and a.date:p.error("--date requires --check")
    try:
        c=load(a.config);r=check(c,day=a.date) if a.check else read_report(c["work_dir"],c["symbol"],c["configuration_id"])
        print(json.dumps(r,allow_nan=False,indent=2))
    except ERRORS as exc:p.error(str(exc))


if __name__=="__main__":main()
