"""Explicit approval, forward monitoring, suspension and rollback of research rules.

This registry is never an input to the active trading strategy or paper queue.
It records local research governance; it assigns no execution authority.
"""
import argparse
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import time

from adaptive_qualification import BASELINE, PLAN, digest, evaluate
import adaptive_shadow as shadow
from journal import writer_lease
from production_status import finite, read_object
from research_runner import write_json
from signal_analytics import _quote

MODE="research_strategy_governance_v1"
STATE_FILE="strategy-governance.json"
MAX_BYTES=64*1024*1024
MAX_EVENTS=128
APPROVAL_MAX_AGE=7*86400
WATCH_STALE=180
QUOTE_STALE=900
SCAN_STALE=1800
# Early suspension requires mature observations, never pending quotes.
EARLY_DRAWDOWN_DELTA_R=1.0
MONITOR_PLAN=dict(approval_max_age_seconds=APPROVAL_MAX_AGE,watch_stale_seconds=WATCH_STALE,
                  quote_stale_seconds=QUOTE_STALE,scan_stale_seconds=SCAN_STALE,
                  early_drawdown_delta_r=EARLY_DRAWDOWN_DELTA_R,window_seconds=shadow.DURATION)
SUSPENSION_REASONS={"source_unavailable_or_integrity_failure","source_settings_changed",
                    "quote_stream_stale_or_invalid","discovery_scan_stale",
                    "baseline_unresolved_excess","selected_unresolved_excess","retention_deteriorated",
                    "negative_stressed_expectancy","negative_paired_improvement","drawdown_deteriorated",
                    "completed_window_rejected"}


def paths(c):
    root=Path(c["work_dir"])
    if root.is_symlink():
        raise ValueError("governance work directory is a symlink")
    root.mkdir(parents=True,exist_ok=True)
    path=root/STATE_FILE
    lock=Path(str(root/"strategy-governance")+".writer-lock.sqlite")
    journals=[Path(c["recording"]["db"])]
    if c.get("paper"):
        journals.append(Path(c["paper"]["db"]))
    protected=[Path(str(j)+suffix) for j in journals for suffix in ("","-wal","-shm","-journal")]
    for p in (path,lock):
        if p.is_symlink() or any(p.resolve()==j.resolve() or
                (p.exists() and j.exists() and p.samefile(j)) for j in protected):
            raise ValueError("governance output overlaps a protected path")
    return root,path


def new_registry(symbol):
    return dict(schema_version=1,mode=MODE,symbol=symbol,monitor_plan=dict(MONITOR_PLAN),
                events=[],evidence={},monitor=None,execution_enabled=False,
                automatic_promotion=False,live_probability=None,completeness_verified=False)


def reason_text(value):
    if not isinstance(value,str) or not 1<=len(value.strip())<=240 or not value.isprintable():
        raise ValueError("explicit printable reason required (1..240 characters)")
    return value.strip()


def archive(s,evidence):
    sha=digest(evidence)
    if sha in s["evidence"] and s["evidence"][sha]!=evidence:
        raise ValueError("evidence digest conflict")
    s["evidence"][sha]=deepcopy(evidence)
    return sha


def append_event(s,kind,ts,detail):
    if len(s["events"])>=MAX_EVENTS:
        raise ValueError("governance history limit reached; retain archive for manual review")
    previous=s["events"][-1]["hash"] if s["events"] else None
    e=dict(index=len(s["events"])+1,kind=kind,ts=ts,detail=detail,previous_hash=previous)
    e["hash"]=digest(e)
    s["events"].append(e)
    return e


def version_id(campaign,ts):
    return digest(dict(campaign_id=campaign,approved_at=ts))


def verify_window(w,approved,expected_id,expected_start):
    if w["campaign_id"]!=expected_id or w["contract"]["start"]!=expected_start:
        raise ValueError("monitor window identity changed")
    fixed=set(approved["contract"])-{"start","end","start_seq","start_fingerprint"}
    if any(w["contract"][k]!=approved["contract"][k] for k in fixed):
        raise ValueError("monitor rule or source changed")
    if w["contract"]["start"]<approved["contract"]["end"] or w["contract"]["start_seq"]<approved["cursor"]:
        raise ValueError("monitor overlaps original evidence")


def derive(s):
    """Validate the hash-linked event history and reconstruct the current designation."""
    if (s["schema_version"]!=1 or s["mode"]!=MODE or s["monitor_plan"]!=MONITOR_PLAN
            or s["execution_enabled"] is not False or s["automatic_promotion"] is not False
            or s["live_probability"] is not None or s["completeness_verified"] is not False
            or not isinstance(s["symbol"],str) or not s["symbol"] or not isinstance(s["events"],list)
            or len(s["events"])>MAX_EVENTS or not isinstance(s["evidence"],dict)):
        raise ValueError("incompatible governance registry")
    symbol=s["symbol"]
    status="baseline"
    version=policy=approved=window_id=window_start=last_evidence=None
    approved_ids=set()
    referenced=set()
    previous=None
    last_ts=0
    passed_windows=0
    suspension=[]
    evidence=s["evidence"]
    def evidence_at(sha):
        if not shadow.hex_digest(sha) or sha not in evidence:
            raise ValueError("missing governance evidence")
        w=evidence[sha]
        if digest(w)!=sha:
            raise ValueError("governance evidence changed")
        referenced.add(sha)
        return shadow.validate_state(w,symbol)

    for index,e in enumerate(s["events"],1):
        if (set(e)!={"index","kind","ts","detail","previous_hash","hash"} or e["index"]!=index
                or not finite(e["ts"]) or e["ts"]<=0 or e["ts"]<last_ts or e["previous_hash"]!=previous
                or e["hash"]!=digest({k:v for k,v in e.items() if k!="hash"})):
            raise ValueError("governance event history changed")
        ts=e["ts"];d=e["detail"];kind=e["kind"]
        if kind=="approved":
            if status!="baseline" or set(d)!={"campaign_id","evidence_sha256","version_id","policy","window_id","reason"}:
                raise ValueError("invalid approval transition")
            w=evidence_at(d["evidence_sha256"])
            result=shadow.project(w)
            if (result["status"]!=shadow.PASS or w["campaign_id"]!=d["campaign_id"]
                    or d["campaign_id"] in approved_ids or d["policy"]!=w["contract"]["policy"]
                    or d["version_id"]!=version_id(d["campaign_id"],ts)
                    or not w["checked_at"]<=ts<=w["contract"]["end"]+APPROVAL_MAX_AGE
                    or not shadow.hex_digest(d["window_id"]) or reason_text(d["reason"])!=d["reason"]):
                raise ValueError("invalid historical approval evidence")
            approved_ids.add(d["campaign_id"])
            approved=w;version=d["version_id"];policy=d["policy"]
            window_id=d["window_id"];window_start=ts
            status="active";suspension=[];last_evidence=None;passed_windows=0
        elif kind=="window_passed":
            if status!="active" or set(d)!={"version_id","evidence_sha256","next_window_id"} or version!=d["version_id"]:
                raise ValueError("invalid window transition")
            w=evidence_at(d["evidence_sha256"])
            verify_window(w,approved,window_id,window_start)
            if shadow.project(w)["status"]!=shadow.PASS or ts!=w["checked_at"] or not shadow.hex_digest(d["next_window_id"]):
                raise ValueError("invalid completed monitoring evidence")
            passed_windows+=1
            last_evidence=d["evidence_sha256"]
            window_id=d["next_window_id"];window_start=ts
        elif kind=="suspended":
            if status!="active" or set(d)!={"version_id","evidence_sha256","reasons"} or version!=d["version_id"]:
                raise ValueError("invalid suspension transition")
            w=evidence_at(d["evidence_sha256"])
            verify_window(w,approved,window_id,window_start)
            reasons=d["reasons"]
            if (not isinstance(reasons,list) or not reasons or len(reasons)!=len(set(reasons))
                    or set(reasons)-SUSPENSION_REASONS or ts<w["checked_at"]):
                raise ValueError("invalid suspension evidence")
            suspension=list(reasons);last_evidence=d["evidence_sha256"];status="suspended"
            window_id=window_start=None
        elif kind=="rolled_back":
            if status not in ("active","suspended") or set(d)!={"version_id","evidence_sha256","reason"} or version!=d["version_id"]:
                raise ValueError("invalid rollback transition")
            if status=="active":
                w=evidence_at(d["evidence_sha256"])
                verify_window(w,approved,window_id,window_start)
                if ts<w["checked_at"]:
                    raise ValueError("rollback predates monitoring evidence")
                last_evidence=d["evidence_sha256"]
            elif d["evidence_sha256"]!=last_evidence:
                raise ValueError("rollback evidence mismatch")
            if reason_text(d["reason"])!=d["reason"]:
                raise ValueError("invalid rollback reason")
            status="baseline";version=policy=approved=window_id=window_start=None
            suspension=[];passed_windows=0
        else:
            raise ValueError("unknown governance event")
        previous=e["hash"];last_ts=ts
    if set(evidence)!=referenced:
        raise ValueError("unreferenced governance evidence")
    if status=="active":
        w=shadow.validate_state(s["monitor"],symbol)
        verify_window(w,approved,window_id,window_start)
        if w["finalized"] or w["checked_at"]<last_ts:
            raise ValueError("active monitor checkpoint invalid")
    elif s["monitor"] is not None:
        raise ValueError("inactive registry contains a mutable monitor")
    return dict(status=status,version_id=version,approved_policy=policy,approved=approved,
                approved_ids=approved_ids,last_ts=last_ts,last_evidence=last_evidence,
                passed_windows=passed_windows,suspension_reasons=suspension)


def project(s,*,now=None):
    d=derive(s)
    now=time.time() if now is None else now
    active=d["status"]=="active"
    w=s["monitor"] if active else s["evidence"].get(d["last_evidence"])
    monitor=shadow.project(w) if w else None
    fresh=bool(active and 0<=now-w["checked_at"]<=WATCH_STALE)
    effective=d["approved_policy"] if fresh else BASELINE
    history=[dict(index=e["index"],kind=e["kind"],ts=e["ts"],version_id=e["detail"].get("version_id"),
                  reason=e["detail"].get("reason"),reasons=e["detail"].get("reasons"),
                  campaign_id=e["detail"].get("campaign_id"),event_hash=e["hash"]) for e in s["events"]]
    return dict(schema_version=1,mode=MODE,symbol=s["symbol"],status=d["status"],
                version_id=d["version_id"],approved_policy=d["approved_policy"],
                effective_research_policy=effective,monitor_fresh=fresh,monitor=monitor,
                passed_windows=d["passed_windows"],suspension_reasons=d["suspension_reasons"],
                history=history,monitor_plan=dict(MONITOR_PLAN),execution_enabled=False,
                automatic_promotion=False,live_probability=None,completeness_verified=False)


def read_report(directory,symbol,*,now=None):
    default=dict(status="not_started",effective_research_policy=BASELINE,execution_enabled=False,
                 live_probability=None,automatic_promotion=False)
    if directory is None:
        return dict(default,status="not_configured")
    path=Path(directory)/STATE_FILE
    if not path.exists() and not path.is_symlink():
        return default
    try:
        s=read_object(path,max_bytes=MAX_BYTES)
        if s["symbol"]!=symbol:
            raise ValueError("governance symbol mismatch")
        return project(s,now=now)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
        return dict(default,status="unavailable")


def load(path,symbol):
    s=read_object(path,max_bytes=MAX_BYTES) if path.exists() else new_registry(symbol)
    if s["symbol"]!=symbol:
        raise ValueError("governance symbol mismatch")
    derive(s)
    return s


def save(path,s,now):
    report=project(s,now=now)
    if len(json.dumps(s,indent=2,allow_nan=False).encode())+1>MAX_BYTES:
        raise ValueError("governance evidence exceeds bounded registry size")
    write_json(path,s)
    return report


def quote_health(db,symbol,now):
    r=db.execute("SELECT kind,observed_ts,payload FROM events WHERE symbol=? AND kind IN ('quote','book') "
                 "ORDER BY seq DESC LIMIT 1",(symbol,)).fetchone()
    if r is None or not finite(r[1]) or not 0<=now-r[1]<=QUOTE_STALE:
        return False
    return bool(_quote(r[0],r[1],json.loads(r[2]))["bid"])


def next_window(approved,db,symbol,now):
    head,_=shadow.head_at(db,symbol)
    c=dict(approved["contract"],start=now,end=now+shadow.DURATION,start_seq=head,
           start_fingerprint=shadow.fingerprint(db,symbol,head))
    return shadow.validate_state(shadow.new_state(c),symbol)


def approve(c,campaign_id,reason,*,now=None):
    reason=reason_text(reason)
    root,path=paths(c)
    with writer_lease(str(root/"strategy-governance")):
        s=load(path,c["symbol"]);d=derive(s)
        if d["status"]!="baseline":
            raise ValueError("rollback current designation before approving another")
        approved=shadow.validate_state(read_object(root/shadow.STATE_FILE,max_bytes=shadow.MAX_STATE_BYTES),c["symbol"])
        if approved["campaign_id"]!=campaign_id or shadow.project(approved)["status"]!=shadow.PASS:
            raise ValueError("specified campaign has not passed prospective shadow")
        if campaign_id in d["approved_ids"]:
            raise ValueError("campaign already approved; require new prospective evidence")
        shadow.ensure_settings(approved,c)
        with closing(shadow.source_connection(c)) as db:
            db.execute("BEGIN")
            head,head_ts=shadow.head_at(db,c["symbol"])
            now=shadow.source_now(now,head_ts)
            if (not approved["checked_at"]<=now<=approved["contract"]["end"]+APPROVAL_MAX_AGE
                    or now<d["last_ts"] or head<approved["cursor"]):
                raise ValueError("approval evidence stale or source regressed")
            for seq,fp in ((approved["contract"]["start_seq"],approved["contract"]["start_fingerprint"]),
                           (approved["cursor"],approved["cursor_fingerprint"])):
                if shadow.fingerprint(db,c["symbol"],seq)!=fp:
                    raise ValueError("approved source checkpoint changed")
            if not quote_health(db,c["symbol"],now):
                raise ValueError("fresh recorded quote required for approval")
            w=next_window(approved,db,c["symbol"],now)
        sha=archive(s,approved)
        append_event(s,"approved",now,dict(campaign_id=campaign_id,evidence_sha256=sha,
                     version_id=version_id(campaign_id,now),policy=approved["contract"]["policy"],
                     window_id=w["campaign_id"],reason=reason))
        s["monitor"]=w
        return save(path,s,now)


def early_reasons(w):
    sample=shadow.sample_from_state(w)
    mature=[r for r in sample["rows"] if r["status"]!="pending"]
    m=evaluate(dict(rows=mature),w["contract"]["policy"])
    reasons=[]
    if len(mature)>=PLAN["min_complete"] and m["unresolved_fraction"]>PLAN["max_unresolved"]:
        reasons.append("baseline_unresolved_excess")
    if m["selected_count"]>=PLAN["min_complete"] and m["selected_unresolved_fraction"]>PLAN["max_unresolved"]:
        reasons.append("selected_unresolved_excess")
    if m["complete"]>=PLAN["min_complete"] and m["retention"]<PLAN["min_retention"]:
        reasons.append("retention_deteriorated")
    if (m["complete"]>=PLAN["min_complete"] and m["selected_complete"]>=PLAN["min_complete"]
            and m["days"]>=PLAN["min_days"] and m["selected_days"]>=PLAN["min_days"]):
        if m["selected_stressed_mean_r"]<=0:
            reasons.append("negative_stressed_expectancy")
        if m["paired_mean_delta_r"]<=-PLAN["min_improvement_r"]:
            reasons.append("negative_paired_improvement")
        if m["selected_drawdown_r"]-m["baseline_drawdown_r"]>=EARLY_DRAWDOWN_DELTA_R:
            reasons.append("drawdown_deteriorated")
    return reasons


def suspend(s,d,w,now,reasons):
    sha=archive(s,w)
    append_event(s,"suspended",now,dict(version_id=d["version_id"],evidence_sha256=sha,reasons=list(dict.fromkeys(reasons))))
    s["monitor"]=None


def monitor(c,*,now=None):
    root,path=paths(c)
    with writer_lease(str(root/"strategy-governance")):
        s=load(path,c["symbol"]);d=derive(s)
        if d["status"]!="active":
            return project(s,now=now)
        w=deepcopy(s["monitor"])
        # A fault in the external source must not publish a partially advanced
        # monitor. Suspend its last intact checkpoint instead.
        clock=time.time() if now is None else now
        safe_ts=max(d["last_ts"],w["checked_at"],clock if finite(clock) else 0)
        try:
            shadow.ensure_settings(w,c)
        except (ValueError,KeyError,TypeError):
            suspend(s,d,s["monitor"],safe_ts,["source_settings_changed"])
            return save(path,s,safe_ts)
        try:
            with closing(shadow.source_connection(c)) as db:
                db.execute("BEGIN")
                shadow.advance_in_connection(db,c,w,now=now)
                checked=w["checked_at"]
                reasons=[]
                if not quote_health(db,c["symbol"],checked):
                    reasons.append("quote_stream_stale_or_invalid")
                last_scan=w["last_scan_trigger"] if w["last_scan_trigger"] is not None else w["contract"]["start"]
                if checked-last_scan>SCAN_STALE:
                    reasons.append("discovery_scan_stale")
                reasons+=early_reasons(w)
                if w["finalized"] and shadow.project(w)["status"]!=shadow.PASS:
                    reasons.append("completed_window_rejected")
                nxt=next_window(d["approved"],db,c["symbol"],checked) if w["finalized"] and not reasons else None
        except (ValueError,KeyError,TypeError,OverflowError,AttributeError,OSError,sqlite3.Error):
            suspend(s,d,s["monitor"],safe_ts,["source_unavailable_or_integrity_failure"])
            return save(path,s,safe_ts)
        if reasons:
            suspend(s,d,w,checked,reasons)
        elif nxt is not None:
            sha=archive(s,w)
            append_event(s,"window_passed",checked,dict(version_id=d["version_id"],evidence_sha256=sha,next_window_id=nxt["campaign_id"]))
            s["monitor"]=nxt
        else:
            s["monitor"]=w
        return save(path,s,checked)


def rollback(c,vid,reason,*,now=None):
    reason=reason_text(reason)
    root,path=paths(c)
    with writer_lease(str(root/"strategy-governance")):
        s=load(path,c["symbol"]);d=derive(s)
        if d["status"] not in ("active","suspended") or vid!=d["version_id"]:
            raise ValueError("rollback requires exact current version ID")
        now=time.time() if now is None else now
        if not finite(now) or now<max(d["last_ts"],s["monitor"]["checked_at"] if s["monitor"] else 0):
            raise ValueError("rollback clock regressed")
        sha=archive(s,s["monitor"]) if s["monitor"] is not None else d["last_evidence"]
        append_event(s,"rolled_back",now,dict(version_id=vid,evidence_sha256=sha,reason=reason))
        s["monitor"]=None
        return save(path,s,now)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",required=True)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--approve",metavar="CAMPAIGN_ID")
    g.add_argument("--rollback",metavar="VERSION_ID")
    g.add_argument("--monitor",action="store_true")
    g.add_argument("--watch",action="store_true")
    g.add_argument("--status",action="store_true")
    p.add_argument("--reason")
    a=p.parse_args()
    if bool(a.approve or a.rollback)!=bool(a.reason):
        p.error("explicit --reason required only for approval or rollback")
    try:
        from automation_config import load as load_config
        c=load_config(a.config)
        while True:
            r=(approve(c,a.approve,a.reason) if a.approve else rollback(c,a.rollback,a.reason) if a.rollback
               else read_report(c["work_dir"],c["symbol"]) if a.status else monitor(c))
            print(json.dumps(r,allow_nan=False),flush=True)
            if not a.watch or r["status"]!="active":
                return
            time.sleep(60)
            c=load_config(a.config)
    except (ValueError,KeyError,TypeError,OSError,sqlite3.Error,OverflowError) as exc:
        p.error(str(exc))
    except KeyboardInterrupt:
        return


if __name__=="__main__":
    main()
