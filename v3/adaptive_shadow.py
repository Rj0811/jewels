"""Locked prospective discovery comparison; reads the recorder, never submits orders."""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time

from adaptive_qualification import (PLAN, POLICIES, BASELINE, REPORT_FILE as QUAL_FILE,
                                    common_sample, evaluate, validate_report, validate_sample, digest)
from opportunity_review import valid_candidate, midnight, PURGE_SECONDS
from production_status import count, finite, read_object
from structure_analytics import outcome, COMPLETE
from structure_discovery import VERSION
from journal import writer_lease
from research_runner import write_json

MODE="prospective_adaptive_shadow_v1"
STATE_FILE="adaptive-shadow.json"
HISTORY_DIR="adaptive-shadow-history"
DURATION=14*86400
MIN_SCAN_FRACTION=.50
MAX_STATE_BYTES=8*1024*1024
PASS="eligible_for_manual_research_review"
BLOCKED_SCAN_REASONS={"warming_up_or_stale_candles","stale_or_wide_quote","structure_not_ready"}


def settings(c):
    r=c["recording"]
    symbol=c["symbol"]
    if not isinstance(symbol,str) or not symbol or not finite(r["tick"]) or r["tick"]<=0 or not finite(r["cost_points"]) or r["cost_points"]<0:
        raise ValueError("invalid source settings")
    return dict(symbol=symbol,source=str(Path(r["db"]).resolve()),tick=r["tick"],cost_points=r["cost_points"])


def paths(c):
    root=Path(c["work_dir"])
    if root.is_symlink():
        raise ValueError("adaptive shadow work directory is a symlink")
    root.mkdir(parents=True,exist_ok=True)
    path=root/STATE_FILE
    lock=Path(str(root/"adaptive-shadow")+".writer-lock.sqlite")
    history=root/HISTORY_DIR
    journals=[Path(c["recording"]["db"])]
    if c.get("paper"):
        journals.append(Path(c["paper"]["db"]))
    protected=[Path(str(j)+suffix) for j in journals for suffix in ("","-wal","-shm","-journal")]
    for p in (path,lock,history):
        if p.is_symlink():
            raise ValueError("adaptive shadow output is a symlink")
        if any(p.resolve()==j.resolve() or (p.exists() and j.exists() and p.samefile(j)) for j in protected):
            raise ValueError("adaptive shadow output overlaps a source journal")
    return root,path,history


def fingerprint(db,symbol,seq):
    if seq==0:
        return None
    row=db.execute("SELECT seq,symbol,kind,exchange_ts,observed_ts,source_id,payload,schema_version "
                   "FROM events WHERE symbol=? AND seq=?",(symbol,seq)).fetchone()
    if row is None:
        raise ValueError("source checkpoint disappeared")
    return digest(list(row))


def head_at(db,symbol):
    row=db.execute("SELECT seq,observed_ts FROM events WHERE symbol=? ORDER BY seq DESC LIMIT 1",(symbol,)).fetchone()
    return row if row else (0,None)


def source_connection(c):
    return sqlite3.connect(Path(c["recording"]["db"]).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)


def source_now(now,head_ts):
    now=time.time() if now is None else now
    if not finite(now) or now<=0 or (head_ts is not None and (not finite(head_ts) or head_ts>now)):
        raise ValueError("source head beyond monitor clock")
    return now


def locked_contract(c,q,now,head,fp):
    validate_report(q,c["symbol"])
    if q["status"]!="eligible_for_prospective_shadow_review":
        raise ValueError("no historically qualified discovery rule")
    cfg=settings(c)
    if q["tick"]!=cfg["tick"] or q["cost_points"]!=cfg["cost_points"]:
        raise ValueError("qualification and recording settings differ")
    if now<midnight(q["end_date_exclusive"]) or not 0<q["source_end_seq"]<=head:
        raise ValueError("qualification source or date boundary unavailable")
    return dict(**cfg,qualification_sha256=digest(q),qualification_source_sha256=q["source_sha256"],
                qualification_source_end_seq=q["source_end_seq"],qualification_end_date=q["end_date_exclusive"],
                policy=q["selected_policy"],discovery_version=VERSION,plan=dict(PLAN),
                start=now,end=now+DURATION,start_seq=head,start_fingerprint=fp,
                min_scan_fraction=MIN_SCAN_FRACTION)


def new_state(contract):
    return dict(schema_version=1,mode=MODE,symbol=contract["symbol"],campaign_id=digest(contract),
                contract=contract,cursor=contract["start_seq"],cursor_fingerprint=contract["start_fingerprint"],
                checked_at=contract["start"],last_event_ts=contract["start"],last_candidate_trigger=None,
                trigger_keys={},last_scan_trigger=None,scan_count=0,eligible_scan_count=0,pre_start_records=0,
                duplicates=0,resets=0,purged=0,skipped_overlap=0,total_candidates=0,rows=[],
                finalized=False,execution_enabled=False,automatic_promotion=False,live_probability=None,
                completeness_verified=False)


def sample_from_state(s):
    c=s["contract"]
    sample=common_sample(dict(start=c["start"],end=c["end"],rows=s["rows"]),c["cost_points"])
    if len(sample["rows"])!=len(s["rows"]) or sample["purged"] or sample["skipped_overlap"]:
        raise ValueError("saved common schedule changed")
    return dict(rows=sample["rows"],total_candidates=s["total_candidates"],
                purged=s["purged"],skipped_overlap=s["skipped_overlap"])


def hex_digest(v):
    return isinstance(v,str) and len(v)==64 and all(x in "0123456789abcdef" for x in v)


def validate_state(s,symbol):
    c=s["contract"]
    if (s["schema_version"]!=1 or s["mode"]!=MODE or s["symbol"]!=symbol or c["symbol"]!=symbol
            or s["campaign_id"]!=digest(c) or c["plan"]!=PLAN or c["discovery_version"]!=VERSION
            or c["policy"] not in set(POLICIES)-{BASELINE} or c["min_scan_fraction"]!=MIN_SCAN_FRACTION
            or not finite(c["start"]) or c["start"]<=0 or c["end"]!=c["start"]+DURATION
            or not finite(c["tick"]) or c["tick"]<=0 or not finite(c["cost_points"]) or c["cost_points"]<0
            or not isinstance(c["source"],str) or not c["source"]
            or not count(c["start_seq"]) or c["start_seq"]==0 or not hex_digest(c["start_fingerprint"])
            or not count(c["qualification_source_end_seq"]) or not 0<c["qualification_source_end_seq"]<=c["start_seq"]
            or not hex_digest(c["qualification_sha256"]) or not hex_digest(c["qualification_source_sha256"])
            or c["start"]<midnight(c["qualification_end_date"])
            or s["execution_enabled"] is not False or s["automatic_promotion"] is not False
            or s["live_probability"] is not None or s["completeness_verified"] is not False):
        raise ValueError("incompatible shadow campaign")
    if (not count(s["cursor"]) or s["cursor"]<c["start_seq"] or not hex_digest(s["cursor_fingerprint"])
            or not finite(s["checked_at"]) or s["checked_at"]<c["start"]
            or not finite(s["last_event_ts"]) or not c["start"]<=s["last_event_ts"]<=s["checked_at"]
            or type(s["finalized"]) is not bool or s["finalized"]!=(s["checked_at"]>=c["end"])):
        raise ValueError("invalid campaign checkpoint")
    for k in ("scan_count","eligible_scan_count","pre_start_records","duplicates","resets","purged","skipped_overlap","total_candidates"):
        if not count(s[k]):
            raise ValueError("invalid campaign count")
    if not 0<=s["eligible_scan_count"]<=s["scan_count"]<=DURATION//60+1:
        raise ValueError("scan count exceeds campaign window")
    for key in ("last_candidate_trigger","last_scan_trigger"):
        ts=s[key]
        if ts is not None and (not finite(ts) or not c["start"]<=ts<c["end"] or ts%60):
            raise ValueError("invalid trigger checkpoint")
    keys=s["trigger_keys"]
    if (not isinstance(keys,dict) or len(keys)>2 or any(k not in ("BUY","SELL") or not hex_digest(v) for k,v in keys.items())
            or (s["last_candidate_trigger"] is None and keys)
            or (s["scan_count"]==0)!=(s["last_scan_trigger"] is None)):
        raise ValueError("invalid candidate or scan checkpoint")
    last_seq=c["start_seq"]
    for row in s["rows"]:
        if (not count(row["seq"]) or not last_seq<row["seq"]<=s["cursor"]
                or row["source"]!="discovery" or not valid_candidate(row["candidate"],row["recorded_ts"])
                or row["candidate"]["executable"] is not False
                or not c["start"]<=row["candidate"]["trigger_ts"]<=row["recorded_ts"]<c["end"]
                or row["status"] not in COMPLETE|{"censored","invalid_entry","pending"}
                or (row["status"]=="pending" and (row["net_points"] is not None or
                    row["recorded_ts"]+PURGE_SECONDS<=s["checked_at"]))):
            raise ValueError("invalid saved shadow observation")
        last_seq=row["seq"]
    sample=sample_from_state(s)
    validate_sample(sample,c["start"],c["end"])
    if s["finalized"] and any(r["status"]=="pending" for r in s["rows"]):
        raise ValueError("finalized campaign has pending rows")
    return s


def project(s):
    c=s["contract"]
    sample=sample_from_state(s)
    metrics=evaluate(sample,c["policy"])
    scan_fraction=min(1,s["eligible_scan_count"]/(DURATION//60))
    coverage_pass=scan_fraction>=MIN_SCAN_FRACTION
    passed=s["finalized"] and coverage_pass and metrics["passes"]
    status=PASS if passed else "completed_rejected" if s["finalized"] else "collecting"
    statuses=dict(Counter(r["status"] for r in s["rows"]))
    return dict(schema_version=1,mode=MODE,symbol=s["symbol"],campaign_id=s["campaign_id"],
                source_qualification_sha256=c["qualification_sha256"],policy=c["policy"],
                start=c["start"],end=c["end"],checked_at=s["checked_at"],start_seq=c["start_seq"],cursor=s["cursor"],
                status=status,finalized=s["finalized"],forward_passed=passed,
                progress_fraction=min(1,max(0,(s["checked_at"]-c["start"])/DURATION)),
                scan_count=s["scan_count"],eligible_scan_count=s["eligible_scan_count"],expected_scan_minutes=DURATION//60,
                scan_fraction=scan_fraction,scan_coverage_gate=coverage_pass,min_scan_fraction=MIN_SCAN_FRACTION,
                counts={k:s[k] for k in ("pre_start_records","duplicates","resets","purged","skipped_overlap","total_candidates")},
                outcomes=statuses,metrics=metrics,plan=dict(PLAN),
                # This counters-over-time measure is not verified complete market data.
                completeness_verified=False,execution_enabled=False,automatic_promotion=False,live_probability=None)


def read_report(directory,symbol):
    unavailable=dict(status="unavailable",execution_enabled=False,live_probability=None)
    if directory is None:
        return dict(unavailable,status="not_configured")
    path=Path(directory)/STATE_FILE
    if not path.exists() and not path.is_symlink():
        return dict(unavailable,status="not_started")
    try:
        s=validate_state(read_object(path,max_bytes=MAX_STATE_BYTES),symbol)
        return project(s)
    except (OSError,ValueError,KeyError,TypeError,OverflowError,AttributeError):
        return unavailable


def start(c,*,now=None):
    root,path,history=paths(c)
    with writer_lease(str(root/"adaptive-shadow")):
        # Active campaigns remain pinned even if the historical report changes.
        old=validate_state(read_object(path,max_bytes=MAX_STATE_BYTES),c["symbol"]) if path.exists() else None
        if old is not None and not old["finalized"]:
            ensure_settings(old,c)
            return project(old)
        q=validate_report(read_object(root/QUAL_FILE),c["symbol"])
        if old is not None and old["contract"]["qualification_sha256"]==digest(q):
            ensure_settings(old,c)
            return project(old)
        with closing(source_connection(c)) as db:
            db.execute("BEGIN")
            head,head_ts=head_at(db,c["symbol"])
            now=source_now(now,head_ts)
            if old is not None and now<old["checked_at"]:
                raise ValueError("campaign clock regressed")
            contract=locked_contract(c,q,now,head,fingerprint(db,c["symbol"],head))
            # Previous qualification is not proof of source identity; at least
            # its recorded source high-water mark must still be present.
            fingerprint(db,c["symbol"],q["source_end_seq"])
        history.mkdir(exist_ok=True)
        for p in history.glob("*.json"):
            archived=validate_state(read_object(p,max_bytes=MAX_STATE_BYTES),c["symbol"])
            if not archived["finalized"]:
                raise ValueError("invalid archived campaign")
            if archived["contract"]["qualification_sha256"]==contract["qualification_sha256"]:
                raise ValueError("qualification already used in a previous campaign")
        if old is not None:
            archive=history/(old["campaign_id"]+".json")
            if archive.exists() or archive.is_symlink():
                if read_object(archive,max_bytes=MAX_STATE_BYTES)!=old:
                    raise ValueError("archived campaign conflict")
            else:
                write_json(archive,old)
        s=validate_state(new_state(contract),c["symbol"])
        write_json(path,s)
        return project(s)


def ensure_settings(s,c):
    if any(s["contract"][k]!=v for k,v in settings(c).items()):
        raise ValueError("locked campaign source settings changed")


def ingest_event(s,seq,kind,ets,ts,p,now):
    c=s["contract"]
    if not finite(ts) or not finite(ets) or ts<=0 or ets<=0 or ts>now or not isinstance(p,dict):
        raise ValueError("invalid source event")
    if ts<c["start"]:
        if s["last_event_ts"]>c["start"]:
            raise ValueError("source observation order regressed")
        s["pre_start_records"]+=1
        return
    if ts<s["last_event_ts"]:
        raise ValueError("source observation order regressed")
    s["last_event_ts"]=ts
    if ts>=c["end"]:
        return
    if kind=="feed_reset":
        s["resets"]+=1
        return
    trigger=p.get("trigger_ts")
    if (p.get("version")!=VERSION or p.get("execution_enabled") is not False or p.get("live_probability") is not None
            or not finite(trigger) or trigger%60 or trigger!=ets or not 0<=ts-trigger<60
            or not finite(p.get("observed_ts")) or p["observed_ts"]!=ts):
        raise ValueError("invalid discovery journal contract")
    if trigger<c["start"]:
        s["pre_start_records"]+=1
        return
    if kind=="structure_scan":
        if s["last_scan_trigger"] is not None and trigger<=s["last_scan_trigger"]:
            if trigger==s["last_scan_trigger"]:
                s["duplicates"]+=1
                return
            raise ValueError("scan trigger regressed")
        reasons=p.get("reasons")
        if not isinstance(reasons,list) or any(not isinstance(x,str) for x in reasons) or not count(p.get("candidate_count")):
            raise ValueError("invalid scan diagnostics")
        s["last_scan_trigger"]=trigger
        s["scan_count"]+=1
        if not BLOCKED_SCAN_REASONS.intersection(reasons):
            s["eligible_scan_count"]+=1
        return
    if not valid_candidate(p,ts) or p.get("executable") is not False or p.get("cost_points")!=c["cost_points"]:
        raise ValueError("invalid discovery candidate or frozen cost mismatch")
    if s["last_candidate_trigger"] is not None and trigger<s["last_candidate_trigger"]:
        raise ValueError("candidate trigger regressed")
    if trigger!=s["last_candidate_trigger"]:
        s["last_candidate_trigger"]=trigger
        s["trigger_keys"]={}
    ident=p["side"]  # Recorder emits at most one candidate per side and trigger.
    payload_hash=digest(p)
    if ident in s["trigger_keys"]:
        if s["trigger_keys"][ident]!=payload_hash:
            raise ValueError("conflicting duplicate candidate")
        s["duplicates"]+=1
        return
    s["trigger_keys"][ident]=payload_hash
    s["total_candidates"]+=1
    if ts+PURGE_SECONDS>=c["end"]:
        s["purged"]+=1
        return
    row=dict(source="discovery",seq=seq,recorded_ts=ts,candidate=p,status="pending",net_points=None)
    # Validate candidate and compute the fixed rule inputs before observing any outcome.
    common_sample(dict(start=c["start"],end=c["end"],rows=[row]),c["cost_points"])
    if s["rows"] and ts<s["rows"][-1]["recorded_ts"]+PURGE_SECONDS:
        s["skipped_overlap"]+=1
        return
    s["rows"].append(row)


def advance_in_connection(db,c,s,*,now=None):
    """Advance a validated shadow in the caller's pinned read transaction.
    No file writes or changes to the recording. Shared by governance.
    """
    validate_state(s,c["symbol"])
    ensure_settings(s,c)
    if s["finalized"]:
        raise ValueError("cannot advance finalized campaign")
    contract=s["contract"]
    head,head_ts=head_at(db,c["symbol"])
    now=source_now(now,head_ts)
    if now<s["checked_at"] or head<s["cursor"]:
        raise ValueError("campaign clock or source head regressed")
    for seq,fp in ((contract["start_seq"],contract["start_fingerprint"]),(s["cursor"],s["cursor_fingerprint"])):
        if fingerprint(db,c["symbol"],seq)!=fp:
            raise ValueError("source checkpoint changed")
    # Journal snapshot is pinned; each update consumes the complete prefix.
    for seq,kind,ets,ts,raw in db.execute(
        "SELECT seq,kind,exchange_ts,observed_ts,payload FROM events WHERE symbol=? "
        "AND seq>? AND seq<=? AND kind IN ('structure_candidate','structure_scan','feed_reset') ORDER BY seq",
        (c["symbol"],s["cursor"],head)):
        ingest_event(s,seq,kind,ets,ts,json.loads(raw),now)
    s["cursor"]=head
    s["cursor_fingerprint"]=fingerprint(db,c["symbol"],head)
    for r in s["rows"]:
        deadline=r["recorded_ts"]+PURGE_SECONDS
        if r["status"]=="pending" and now>=deadline:
            result=outcome(db,c["symbol"],r["seq"],r["recorded_ts"],r["candidate"],
                           deadline,contract["cost_points"])
            if result["status"]=="pending":
                raise ValueError("outcome remained pending after fixed deadline")
            r.update(result)
    s["checked_at"]=now
    s["finalized"]=now>=contract["end"]
    return validate_state(s,c["symbol"])


def update(c,*,now=None):
    root,path,_=paths(c)
    with writer_lease(str(root/"adaptive-shadow")):
        if not path.exists():
            raise ValueError("start the adaptive shadow campaign first")
        s=validate_state(read_object(path,max_bytes=MAX_STATE_BYTES),c["symbol"])
        ensure_settings(s,c)
        if s["finalized"]:
            return project(s)
        with closing(source_connection(c)) as db:
            db.execute("BEGIN")
            advance_in_connection(db,c,s,now=now)
        write_json(path,s)
        return project(s)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",required=True)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--start",action="store_true")
    g.add_argument("--update",action="store_true")
    g.add_argument("--watch",action="store_true",help="Refresh once per minute until the fixed campaign ends")
    a=p.parse_args()
    try:
        from automation_config import load
        c=load(a.config)
        while True:
            report=start(c) if a.start else update(c)
            print(json.dumps(report,allow_nan=False),flush=True)
            if not a.watch or report["finalized"]:
                return
            time.sleep(60)
            c=load(a.config)
    except (ValueError,KeyError,TypeError,OSError,sqlite3.Error,OverflowError) as exc:
        p.error(str(exc))
    except KeyboardInterrupt:
        return


if __name__=="__main__":
    main()
