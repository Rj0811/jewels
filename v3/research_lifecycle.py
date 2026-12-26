"""Opt-in automated research lifecycle. No approval, allocation or execution authority."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
import time

import adaptive_qualification as qualification
import adaptive_shadow as shadow
import opportunity_review as review
import strategy_governance as governance
from journal import writer_lease
from production_status import finite, read_object
from research_runner import write_json

MODE="automated_research_lifecycle_v1"
REPORT="research-lifecycle.json"
DAYS="research-lifecycle-days"
INTERVAL=60
STALE=180
REVIEW_INTERVAL=3600
REGIMES={"bullish_trend","bearish_trend","balanced","choppy","transition","unknown"}
ERRORS=(OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError,sqlite3.Error)
QUAL_AGE=7*86400


def validate_config(v):
    if not isinstance(v,dict) or set(v)!={"enabled"} or v["enabled"] is not True:
        raise ValueError("research_lifecycle must be null or {enabled: true}")
    return dict(enabled=True)


def local_day(now):
    return datetime.fromtimestamp(now,review.IST).date()


def window(now):
    end=local_day(now)
    end-=timedelta(days=end.weekday())
    return tuple(x.isoformat() for x in (end-timedelta(days=14),end-timedelta(days=7),end))


def base(c,now):
    return dict(schema_version=1,mode=MODE,symbol=c["symbol"],configuration_id=c["configuration_id"],
                checked_at=now,execution_enabled=False,automatic_promotion=False,live_probability=None,
                completeness_verified=False)


def owned(c):
    if not c.get("research_lifecycle"):
        raise ValueError("research lifecycle disabled")
    root=Path(c["work_dir"])
    if root.is_symlink() or not (root/"launcher.json").is_file():
        raise ValueError("initialize launcher before research lifecycle")
    marker=read_object(root/"launcher.json")
    if (marker.get("mode")!="automation_status" or marker.get("symbol")!=c["symbol"]
            or marker.get("configuration_id")!=c["configuration_id"]):
        raise ValueError("launcher configuration does not match lifecycle")
    # Reuse source/output isolation checks. Configuration already separates
    # the root from source inputs. Also refuse symlink/hardlink outputs.
    governance.paths(c);shadow.paths(c)
    protected=[Path(str(c[k]["db"])+suffix) for k in ("recording","paper") if c.get(k)
               for suffix in ("","-wal","-shm","-journal")]
    for p in (root/REPORT,root/DAYS,root/("research-lifecycle.writer-lock.sqlite"),
              root/("research-lifecycle-daily.writer-lock.sqlite"),root/review.REPORT_FILE,
              root/qualification.REPORT_FILE,root/qualification.HISTORY_DIR):
        if p.is_symlink() or any(p.resolve()==j.resolve() or (p.exists() and j.exists() and p.samefile(j))
                                 for j in protected):
            raise ValueError("unsafe lifecycle output")
    return root


def snapshots(c,now):
    root=c["work_dir"];symbol=c["symbol"]
    return governance.read_report(root,symbol,now=now),shadow.read_report(root,symbol),qualification.read_report(root,symbol)


def outstanding(g,s,now):
    if g["status"] in ("active","suspended","unavailable"):
        return "governance_"+g["status"]
    if s["status"] in ("collecting","unavailable"):
        return "shadow_"+s["status"]
    used={e.get("campaign_id") for e in g.get("history",[]) if e["kind"]=="approved"}
    if s["status"]==shadow.PASS and s["campaign_id"] not in used and now<=s["end"]+governance.APPROVAL_MAX_AGE:
        return "awaiting_manual_approval"
    return None


def ready_q(c,s,q,now):
    if q["status"]!="eligible_for_prospective_shadow_review":
        return False
    raw=qualification.validate_report(read_object(c["work_dir"]/qualification.REPORT_FILE),c["symbol"])
    if raw["tick"]!=c["recording"]["tick"] or raw["cost_points"]!=c["recording"]["cost_points"]:
        raise ValueError("qualification settings differ")
    end=review.midnight(raw["end_date_exclusive"])
    if not 0<=now-end<=QUAL_AGE or qualification.digest(raw)==s.get("source_qualification_sha256"):
        return False
    # A prior archived qualification must not restart a campaign.
    for p in (c["work_dir"]/shadow.HISTORY_DIR).glob("*.json"):
        old=shadow.validate_state(read_object(p,max_bytes=shadow.MAX_STATE_BYTES),c["symbol"])
        if old["contract"]["qualification_sha256"]==qualification.digest(raw):
            return False
    return True


def tick(c,*,now=None):
    """One fast watchdog check, independent of the historical review process."""
    now=time.time() if now is None else now
    root=owned(c)
    with writer_lease(root/"research-lifecycle"):
        g,s,q=snapshots(c,now)
        alerts=[]
        action="idle"
        try:
            if g["status"]=="active":
                g=governance.monitor(c,now=now)
                action="governance_monitored"
            elif g["status"] in ("suspended","unavailable"):
                action="manual_governance_review_required"
            elif s["status"]=="collecting":
                s=shadow.update(c,now=now)
                action="shadow_updated"
            elif outstanding(g,s,now):
                action=outstanding(g,s,now)
            elif ready_q(c,s,q,now):
                with closing(shadow.source_connection(c)) as db:
                    if not governance.quote_health(db,c["symbol"],now):
                        action="waiting_for_fresh_quote"
                    else:
                        action="start_shadow"
                if action=="start_shadow":
                    s=shadow.start(c,now=now)
                    action="shadow_started"
        except ERRORS:
            action="check_failed"
            alerts.append("lifecycle_check_failed")
        # Independent context campaign; no promotion or activation here.
        from context_research import read_report as context_report, update as update_context
        context_status="not_started"
        try:
            cr=context_report(root,c["symbol"])
            context_status=(cr["forward"] or {}).get("status","not_started")
            if context_status=="collecting":
                context_status=update_context(c,now=now)["status"]
            if context_status=="unavailable":alerts.append("context_artifact_unavailable")
        except ERRORS:
            context_status="check_failed";alerts.append("context_forward_check_failed")
        # Separate matched-exit campaign; no governance or paper authority.
        from position_research import read_report as position_report, update as update_position
        position_status="not_started"
        try:
            pr=position_report(root,c["symbol"])
            position_status=(pr["forward"] or {}).get("status","not_started")
            if position_status=="collecting":
                position_status=update_position(c,now=now)["status"]
            if position_status=="unavailable":alerts.append("position_artifact_unavailable")
        except ERRORS:
            position_status="check_failed";alerts.append("position_forward_check_failed")
        # A manually started research-only depth campaign; never auto-start.
        from depth_research import read_report as depth_report, update as update_depth
        depth_status="not_started"
        try:
            dr=depth_report(root,c["symbol"])
            depth_status=(dr["forward"] or {}).get("status","not_started")
            if depth_status=="collecting":
                depth_status=update_depth(c,now=now)["status"]
            if depth_status=="unavailable" or (dr["review"] or {}).get("status")=="unavailable":
                alerts.append("depth_artifact_unavailable")
        except ERRORS:
            depth_status="check_failed";alerts.append("depth_forward_check_failed")
        # The hypothesis has no execution authority; update only an explicitly
        # started prospective campaign, never select or change it here.
        from improvement_research import read_report as improvement_report, update as update_improvement
        improvement_status="not_started"
        try:
            ir=improvement_report(root,c["symbol"])
            improvement_status=(ir["forward"] or {}).get("status","not_started")
            if improvement_status=="collecting":
                improvement_status=update_improvement(c,now=now)["status"]
            if improvement_status=="unavailable" or (ir["proposal"] or {}).get("status")=="unavailable":
                alerts.append("improvement_artifact_unavailable")
        except ERRORS:
            improvement_status="check_failed";alerts.append("improvement_forward_check_failed")
        # Diagnose the locked depth campaign after updating it. Never approve,
        # suspend, allocate or alter execution based on these observations.
        from execution_readiness import check as check_readiness
        readiness_status="not_started"
        try:
            rd=check_readiness(c,now=now)
            readiness_status=rd["status"]
            if readiness_status=="attention":alerts.append("execution_readiness_attention")
            elif rd.get("alerts") and readiness_status=="collecting_evidence":
                alerts.append("execution_readiness_evidence_pending")
        except ERRORS:
            readiness_status="check_failed";alerts.append("execution_readiness_check_failed")
        # Re-read durable projections after mutations or partial errors.
        g,s,q=snapshots(c,now)
        if g["status"]=="suspended": alerts.append("governance_suspended")
        if g["status"]=="active" and not g.get("monitor_fresh"): alerts.append("governance_watcher_stale")
        if any(x["status"]=="unavailable" for x in (g,s,q)): alerts.append("research_artifact_unavailable")
        if outstanding(g,s,now)=="awaiting_manual_approval": alerts.append("manual_approval_pending")
        result=dict(**base(c,now),status="attention" if alerts else "observing",action=action,alerts=alerts,
                    governance_status=g["status"],shadow_status=s["status"],qualification_status=q["status"],
                    context_forward_status=context_status,position_forward_status=position_status,depth_forward_status=depth_status,improvement_forward_status=improvement_status,execution_readiness_status=readiness_status,effective_research_policy=g["effective_research_policy"],
                    campaign_id=s.get("campaign_id"),version_id=g.get("version_id"))
        write_json(root/REPORT,result)
        return result


def qualification_history(c):
    root=c["work_dir"]
    paths=sorted((root/qualification.HISTORY_DIR).glob("*.json"))
    current=root/qualification.REPORT_FILE
    if current.exists(): paths.append(current)
    return [qualification.validate_report(read_object(p),c["symbol"]) for p in paths]


def historical_review(c,now):
    """At most one completed weekly experiment; no holdout reuse or auto approval."""
    g,s,q=snapshots(c,now)
    blocked=outstanding(g,s,now)
    if blocked: return dict(status=blocked)
    if q["status"]=="unavailable": return dict(status="qualification_unavailable")
    if ready_q(c,s,q,now): return dict(status="qualification_waiting_for_shadow")
    start,cut,end=window(now)
    bounds=dict(start_date=start,cutoff_date=cut,end_date_exclusive=end)
    lo,mid,hi=map(review.midnight,(start,cut,end))
    for prior in qualification_history(c):
        if prior["end_date_exclusive"]==end:
            return dict(status="weekly_window_already_reviewed",**bounds)
        if prior["holdout"] is not None and max(mid,review.midnight(prior["cutoff_date"]))<min(hi,review.midnight(prior["end_date_exclusive"])):
            return dict(status="holdout_reserved",**bounds)
    with closing(shadow.source_connection(c)) as db:
        db.execute("BEGIN")
        first,last=db.execute("SELECT MIN(observed_ts),MAX(observed_ts) FROM events WHERE symbol=?",(c["symbol"],)).fetchone()
        if first is None or first>lo or last<hi:
            return dict(status="waiting_for_full_calendar_span",**bounds)
    cfg=c["recording"]
    evidence=review.review(cfg["db"],c["symbol"],cfg["tick"],start,cut,end,cost_points=cfg["cost_points"],now=now)
    review.validate_review(evidence,c["symbol"])
    if evidence["status"]=="no_recorded_decisions":
        return dict(status="waiting_for_recorded_decisions",**bounds)
    # Re-check lifecycle before publishing; existing qualification's own writer
    # lease reserves holdouts even against concurrent manual qualification.
    g,s,q=snapshots(c,now)
    if outstanding(g,s,now) or ready_q(c,s,q,now):
        return dict(status="lifecycle_changed_during_review",**bounds)
    path=c["work_dir"]/review.REPORT_FILE
    if path.exists(): review.validate_review(read_object(path,max_bytes=64*1024*1024),c["symbol"])
    if len(json.dumps(evidence,indent=2,allow_nan=False).encode())+1>64*1024*1024:
        raise ValueError("review exceeds report limit")
    result=qualification.publish(evidence,c["symbol"],c["work_dir"])
    write_json(path,evidence)
    return dict(status=result["status"],selected_policy=result["selected_policy"],**bounds)


def regime_summary(c,day):
    """Last recorded classification per minute; no inferred regime or trade."""
    hi=review.midnight(day.isoformat())+86400
    with closing(shadow.source_connection(c)) as db:
        db.execute("BEGIN")
        days=[]
        for start in (hi-2*86400,hi-86400):
            minutes={}
            for index,(ts,raw) in enumerate(db.execute("SELECT observed_ts,payload FROM events WHERE symbol=? AND kind='intelligence' AND observed_ts>=? AND observed_ts<? ORDER BY observed_ts,seq LIMIT 100001",(c["symbol"],start,start+86400)),1):
                if index>100000: raise ValueError("regime observation limit exceeded")
                if not finite(ts): raise ValueError("invalid regime observation")
                p=json.loads(raw);v=review.context(p).get("regime","unknown")
                minutes[int(ts//60)]=v if isinstance(v,str) and v in REGIMES else "unknown"
                # Limit is checked independently of distinct minute count.
            # The recorder emits at a much lower rate; a capped source is
            # explicitly unavailable rather than implying full coverage.
            n=len(minutes)
            counts=Counter(minutes.values())
            known=n-counts.get("unknown",0)
            ordered=sorted(((v,k) for k,v in counts.items() if k!="unknown"),reverse=True)
            dominant=ordered[0][1] if known>=120 and ordered and ordered[0][0]/known>=.5 and (len(ordered)==1 or ordered[0][0]>ordered[1][0]) else None
            days.append(dict(day=datetime.fromtimestamp(start,review.IST).date().isoformat(),observed_minutes=n,known_minutes=known,counts=dict(counts),dominant=dominant))
    a,b=days
    changed=a["dominant"] is not None and b["dominant"] is not None and a["dominant"]!=b["dominant"]
    return dict(previous=a,current=b,dominant_regime_changed=changed,completeness_verified=False)


def daily(c,*,now=None):
    """Publish one immutable daily report; historical review never blocks watchdog."""
    live_clock=now is None
    now=time.time() if live_clock else now
    root=owned(c);folder=root/DAYS;folder.mkdir(exist_ok=True)
    # Independent mature-day report can become available after 01:00 IST.
    # Check before the historical daily report's immutable early return.
    from trade_postmortem import check as check_postmortem
    try:
        postmortem=check_postmortem(c,now=now,once=True)
        postmortem_status=postmortem["status"]
    except ERRORS:
        postmortem_status="check_failed"
    # Only the fixed dated development window is eligible; the proposal is
    # immutable once evaluated. No automatic prospective start or promotion.
    from improvement_research import propose as propose_improvement
    try:
        improvement_result=propose_improvement(c,now=now)
        improvement_status=improvement_result["status"]
    except ERRORS:
        improvement_status="check_failed"
    day=local_day(now)-timedelta(days=1);path=folder/(day.isoformat()+".json")
    with writer_lease(root/"research-lifecycle-daily"):
        if path.exists() or path.is_symlink():
            r=read_object(path)
            validate_daily(r,c["symbol"],day.isoformat())
            return r
        alerts=[]
        if postmortem_status in ("attention","check_failed"):alerts.append("trade_postmortem_"+postmortem_status)
        if improvement_status=="check_failed":alerts.append("improvement_proposal_check_failed")
        try: regimes=regime_summary(c,day)
        except ERRORS:
            regimes=None;alerts.append("regime_observations_unavailable")
        if regimes and regimes["dominant_regime_changed"]: alerts.append("dominant_regime_changed")
        try: result=historical_review(c,now)
        except ERRORS:
            result=dict(status="review_failed");alerts.append("historical_review_failed")
        from context_research import daily as context_daily
        try: context_result=context_daily(c,now=now)
        except ERRORS:
            context_result=dict(status="context_review_failed");alerts.append("context_review_failed")
        from position_research import daily as position_daily
        try: position_result=position_daily(c,now=now)
        except ERRORS:
            position_result=dict(status="position_review_failed");alerts.append("position_review_failed")
        checked=time.time() if live_clock else now
        g,s,q=snapshots(c,checked)
        if g["status"]=="suspended": alerts.append("governance_suspended")
        if result["status"]=="qualification_unavailable" or any(x["status"]=="unavailable" for x in (g,s,q)):
            alerts.append("research_artifact_unavailable")
        r=dict(**base(c,checked),day=day.isoformat(),status="attention" if alerts else "reviewed",
               qualification_review=result,context_review=context_result,position_review=position_result,trade_postmortem_status=postmortem_status,improvement_proposal_status=improvement_status,regimes=regimes,alerts=alerts,
               governance_status=g["status"],shadow_status=s["status"],qualification_status=q["status"],
               effective_research_policy=g["effective_research_policy"],
               shadow_metrics=s.get("metrics"),monitor_metrics=(g.get("monitor") or {}).get("metrics"))
        write_json(path,r)
        return r


def validate_base(r,symbol):
    if (r["schema_version"]!=1 or r["mode"]!=MODE or r["symbol"]!=symbol
            or r["execution_enabled"] is not False or r["automatic_promotion"] is not False
            or r["live_probability"] is not None or r["completeness_verified"] is not False
            or not finite(r["checked_at"]) or r["checked_at"]<=0):
        raise ValueError("invalid lifecycle report")
    return r


def validate_daily(r,symbol,day):
    validate_base(r,symbol)
    if r["day"]!=day or r["status"] not in ("reviewed","attention"):
        raise ValueError("invalid daily lifecycle report")
    return r


def read_report(directory,symbol,configuration_id=None,*,now=None):
    now=time.time() if now is None else now
    result=dict(status="not_configured" if directory is None else "missing",daily=None,
                execution_enabled=False,automatic_promotion=False,live_probability=None)
    if directory is None:return result
    root=Path(directory)
    try:
        p=root/REPORT
        if p.exists() or p.is_symlink():
            r=validate_base(read_object(p),symbol)
            if configuration_id is not None and r["configuration_id"]!=configuration_id:
                result["status"]="configuration_mismatch"
            elif not 0<=now-r["checked_at"]<=STALE:
                result.update(status="stale",checked_at=r["checked_at"],alerts=["lifecycle_watcher_stale"])
            else:
                result.update(r)
        day=(local_day(now)-timedelta(days=1)).isoformat()
        p=root/DAYS/(day+".json")
        if (root/DAYS).is_symlink(): raise ValueError("unsafe daily directory")
        if p.exists() or p.is_symlink():
            r=validate_daily(read_object(p),symbol,day)
            if configuration_id is None or r["configuration_id"]==configuration_id:
                result["daily"]=r
    except ERRORS:
        return dict(status="unavailable",daily=None,execution_enabled=False,automatic_promotion=False,live_probability=None)
    return result


def main():
    from automation_config import load
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",required=True);p.add_argument("--expected-config-id")
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--watch",action="store_true");g.add_argument("--daily",action="store_true");g.add_argument("--status",action="store_true")
    a=p.parse_args()
    try:
        while True:
            c=load(a.config)
            if a.expected_config_id and c["configuration_id"]!=a.expected_config_id:
                raise ValueError("configuration changed; restart supervisor")
            r=read_report(c["work_dir"],c["symbol"],c["configuration_id"]) if a.status else daily(c) if a.daily else tick(c)
            # Only action/status and fixed codes enter rotating service logs.
            print(json.dumps({k:r[k] for k in ("status","action","alerts","checked_at") if k in r},allow_nan=False),flush=True)
            if not a.watch:return
            time.sleep(INTERVAL)
    except KeyboardInterrupt:return
    except ERRORS as e:p.error(str(e))


if __name__=="__main__":main()
