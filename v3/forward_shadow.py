"""Prospective, persistent baseline/quality-filter quote observation; no orders."""
import argparse
from collections import Counter,defaultdict
from contextlib import closing
from datetime import datetime,timedelta
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import time

from execution_feasibility import candidate_valid
from journal import writer_lease
from production_status import count,finite,flag_contract,read_object
from quality_validation import COMPLETE,outcome
from research_runner import write_json
from signal_analytics import IST
from signal_quality import VERSION,REGIMES,MODELS,absent,recorded

MODE="forward_shadow_monitor"
BATCH=256
MAX_ROWS=50000
GRACE=5
POLICIES=("baseline","filtered")
MONITOR_MIN_COMPLETE=20
MONITOR_MAX_UNRESOLVED=.10
DECISIONS={"attempted","invalid","skipped_overlap","rejected_unscored","rejected_below_threshold"}
OUTCOMES=COMPLETE|{"pending","censored","not_attempted"}


def validate_config(p):
    if not isinstance(p,dict) or set(p)!={"campaign","threshold","interval_seconds","horizon","max_gap","cost_points"}:
        raise ValueError("explicit shadow settings required")
    if not isinstance(p["campaign"],str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}",p["campaign"]):
        raise ValueError("invalid shadow campaign name")
    if type(p["threshold"])!=int or not 1<=p["threshold"]<=100:
        raise ValueError("reviewed integer score threshold required")
    if type(p["interval_seconds"])!=int or not 10<=p["interval_seconds"]<=300:
        raise ValueError("shadow interval must be 10..300 seconds")
    if (not all(finite(p[k]) for k in ("horizon","max_gap","cost_points")) or
        not 0<p["horizon"]<=3600 or not 0<p["max_gap"]<=5 or p["cost_points"]<0):
        raise ValueError("invalid shadow horizon, gap or cost")
    return p


def dump(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False)


def campaign_identity(c):
    cfg=validate_config(c["shadow"])
    # Interval is operational only; evidence settings and source cannot change in place.
    policy={k:v for k,v in cfg.items() if k!="interval_seconds"}
    source=c["recording"]
    contract=dict(source=str(Path(source["db"]).resolve()),symbol=c["symbol"],score_version=VERSION,
                  recording={k:source[k] for k in ("tick","target","stop","cost_points")},policy=policy)
    if c.get("system_qualification"):
        q=c["system_qualification"]
        contract["qualification"]={k:v for k,v in q.items() if k!="interval_seconds"}
    return hashlib.sha256(dump(contract).encode()).hexdigest()


def paths(c):
    root=Path(c["work_dir"])
    if root.is_symlink():raise ValueError("shadow work directory is a symlink")
    ledger=root/("shadow-forward-"+c["shadow"]["campaign"]+".sqlite")
    report=root/"forward-shadow.json"
    for p in (ledger,report,Path(str(ledger)+".writer-lock.sqlite"),Path(str(ledger)+"-journal"),
              Path(str(ledger)+"-wal"),Path(str(ledger)+"-shm")):
        if p.is_symlink():raise ValueError("shadow output is a symlink")
    return ledger,report


def fingerprint(db,symbol,seq):
    if seq==0:return None
    row=db.execute("SELECT seq,symbol,kind,exchange_ts,observed_ts,payload,schema_version FROM events WHERE symbol=? AND seq=?",
                   (symbol,seq)).fetchone()
    if row is None:raise ValueError("source checkpoint disappeared; start a new reviewed campaign")
    return hashlib.sha256(dump(list(row)).encode()).hexdigest()


def init_ledger(db):
    db.execute("CREATE TABLE IF NOT EXISTS shadow_meta (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS shadow_observations(
        seq INTEGER PRIMARY KEY, identity TEXT UNIQUE, observed_ts REAL NOT NULL, deadline REAL NOT NULL,
        candidate TEXT, quality TEXT NOT NULL, baseline TEXT NOT NULL, filtered TEXT NOT NULL,
        outcome TEXT NOT NULL, net_points REAL, exit_ts REAL, resolved_at REAL)""")
    db.execute("CREATE INDEX IF NOT EXISTS shadow_pending ON shadow_observations(outcome,seq)")


def new_meta(source,c,now,head):
    fp=fingerprint(source,c["symbol"],head)
    return dict(identity=campaign_identity(c),started_at=now,start_seq=head,start_fingerprint=fp,
                cursor=head,cursor_fingerprint=fp,last_checked=now,last_candidate_ts=now,
                next_base=now,next_filtered=now,duplicates=0,pre_start_records=0,records=0)


def decisions(candidate,q,t,deadline,meta,threshold):
    if candidate is None:return "invalid","invalid"
    base="skipped_overlap" if t<meta["next_base"] else "attempted"
    if base=="attempted":meta["next_base"]=deadline
    if q["status"]!="scored":filtered="rejected_unscored"
    elif q["score"]<threshold:filtered="rejected_below_threshold"
    elif t<meta["next_filtered"]:filtered="skipped_overlap"
    else:filtered="attempted";meta["next_filtered"]=deadline
    return base,filtered


def ingest(source,ledger,c,meta,head,now):
    symbol=c["symbol"];cfg=c["shadow"]
    rows=source.execute("SELECT seq,observed_ts,payload FROM events WHERE symbol=? AND kind='candidate' AND seq>? AND seq<=? ORDER BY seq LIMIT ?",
                        (symbol,meta["cursor"],head,BATCH+1)).fetchall()
    deferred=False
    for seq,t,raw in rows[:BATCH]:
        if not finite(t) or t>now:raise ValueError("source candidate timestamp is beyond monitor clock")
        if t<meta["started_at"]:
            # Late historical insertions do not become prospective opportunities.
            if meta["last_candidate_ts"]>meta["started_at"]:raise ValueError("source candidate observation order regressed")
            meta["pre_start_records"]+=1;meta["cursor"]=seq;continue
        if t<meta["last_candidate_ts"]:raise ValueError("source candidate observation order regressed")
        # Recorder commits candidate before its adjacent intelligence record.
        # Do not finalize an unavailable score while that commit may be in flight.
        next_row=source.execute("SELECT seq FROM events WHERE symbol=? AND seq>? AND seq<=? ORDER BY seq LIMIT 1",(symbol,seq,head)).fetchone()
        if next_row is None and now-t<GRACE:
            deferred=True;break
        p=json.loads(raw)
        if not isinstance(p,dict):p={}
        valid=candidate_valid(p,t)
        key=dump([p["model"],p["side"],p["trigger_ts"]]) if valid else None
        if key is not None and ledger.execute("SELECT 1 FROM shadow_observations WHERE identity=?",(key,)).fetchone():
            meta["duplicates"]+=1
        else:
            if meta["records"]>=MAX_ROWS:raise ValueError("shadow campaign row limit reached; start a new reviewed campaign")
            q=recorded(source,symbol,seq,t,p) if valid else absent("invalid_candidate")
            candidate={k:p[k] for k in ("model","side","trigger_ts","observed_ts","entry_reference","stop_reference","target_reference")} if valid else None
            deadline=t+cfg["horizon"]+2*cfg["max_gap"]
            base,filtered=decisions(candidate,q,t,deadline,meta,cfg["threshold"])
            state="pending" if "attempted" in (base,filtered) else "not_attempted"
            ledger.execute("INSERT INTO shadow_observations VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (seq,key,t,deadline,dump(candidate) if valid else None,dump(q),base,filtered,state,None,None,None))
            meta["records"]+=1
        meta["last_candidate_ts"]=t;meta["cursor"]=seq
    if not deferred and len(rows)<=BATCH:meta["cursor"]=head
    meta["cursor_fingerprint"]=fingerprint(source,symbol,meta["cursor"])
    return deferred or len(rows)>BATCH


def resolve(source,ledger,c,now):
    cfg=c["shadow"]
    # Pending observations can close early; unresolved paths receive no P&L
    # until the full conservative label horizon has elapsed.
    for seq,t,deadline,raw in ledger.execute("SELECT seq,observed_ts,deadline,candidate FROM shadow_observations WHERE outcome='pending' ORDER BY seq").fetchall():
        r=outcome(source,c["symbol"],seq,json.loads(raw),t,min(now,deadline),cfg)
        if r["status"] in COMPLETE or now>=deadline:
            ledger.execute("UPDATE shadow_observations SET outcome=?,net_points=?,exit_ts=?,resolved_at=? WHERE seq=? AND outcome='pending'",
                           (r["status"],r["net_points"],r["exit_ts"],now,seq))


def metrics(rows,policy):
    decision=Counter(r[policy] for r in rows)
    out=Counter(r["outcome"] for r in rows if r[policy]=="attempted")
    closed=[r["net_points"] for r in rows if r[policy]=="attempted" and r["outcome"] in COMPLETE]
    n=len(closed)
    return dict(candidates=len(rows),attempted=decision["attempted"],skipped_overlap=decision["skipped_overlap"],
                invalid=decision["invalid"],rejected_unscored=decision["rejected_unscored"],
                rejected_below_threshold=decision["rejected_below_threshold"],pending=out["pending"],censored=out["censored"],
                complete=n,targets=out["target"],stops=out["stop"],timeouts=out["timeout"],
                positive_net=sum(x>0 for x in closed),total_net_points=math.fsum(closed) if n else None,
                mean_net_points=math.fsum(closed)/n if n else None,observed_target_rate=out["target"]/n if n else None)


def summary(rows):
    m={k:metrics(rows,k) for k in POLICIES}
    def detail(items):
        closed=[r["net_points"] for r in items if r["outcome"] in COMPLETE]
        return dict(attempted=len(items),complete=len(closed),pending=sum(r["outcome"]=="pending" for r in items),
                    censored=sum(r["outcome"]=="censored" for r in items),positive=sum(x>0 for x in closed),
                    negative=sum(x<0 for x in closed),positive_points=math.fsum(max(0,x) for x in closed),
                    negative_points=math.fsum(min(0,x) for x in closed))
    base_only=[r for r in rows if r["baseline"]=="attempted" and r["filtered"]!="attempted"]
    reject=[r for r in base_only if r["filtered"] in ("rejected_unscored","rejected_below_threshold")]
    scores=[r["score"] for r in rows if r["quality_status"]=="scored"]
    return dict(**m,scored=len(scores),mean_score=math.fsum(scores)/len(scores) if scores else None,
                regime_counts=dict(sorted(Counter(r["regime"] for r in rows).items())),
                common_attempts=sum(r["baseline"]==r["filtered"]=="attempted" for r in rows),
                baseline_only_rejected=detail(reject),
                baseline_only_overlap=detail([r for r in base_only if r["filtered"]=="skipped_overlap"]),
                newly_admitted=detail([r for r in rows if r["filtered"]=="attempted" and r["baseline"]!="attempted"]))


def model_groups(rows):
    groups=defaultdict(list)
    for r in rows:
        groups[r["model"] if r["model"] in MODELS else "unknown"].append(r)
    return {k:summary(v) for k,v in sorted(groups.items())}


def comparison(recent,previous):
    """Fixed descriptive monitoring gates, not statistical significance or authorization."""
    def compare(a,b):
        adequate=all(m["complete"]>=MONITOR_MIN_COMPLETE and
            (m["pending"]+m["censored"])/m["attempted"]<=MONITOR_MAX_UNRESOLVED for m in (a,b))
        if not adequate:return dict(status="insufficient",mean_delta_points=None)
        delta=a["mean_net_points"]-b["mean_net_points"]
        return dict(status="lower_mean" if delta<0 else "not_lower",mean_delta_points=delta)
    return dict(min_complete=MONITOR_MIN_COMPLETE,max_unresolved_fraction=MONITOR_MAX_UNRESOLVED,
                filtered_vs_baseline=compare(recent["filtered"],recent["baseline"]),
                filtered_vs_previous_week=compare(recent["filtered"],previous["filtered"]))


def report(source,ledger,c,meta,head,now,backlog):
    rows=[];days=defaultdict(list)
    today=datetime.fromtimestamp(now,IST).date()
    for seq,t,deadline,raw,qraw,base,filtered,state,net,exit_ts,resolved in ledger.execute(
        "SELECT seq,observed_ts,deadline,candidate,quality,baseline,filtered,outcome,net_points,exit_ts,resolved_at FROM shadow_observations ORDER BY seq"):
        candidate=json.loads(raw) if raw else {};q=json.loads(qraw)
        r=dict(seq=seq,observed_ts=t,deadline=deadline,model=candidate.get("model"),side=candidate.get("side"),
               quality_status=q["status"],score=q["score"],regime=q["inputs"]["regime"] if q["status"]=="scored" else "unknown",
               baseline=base,filtered=filtered,
               outcome=state,net_points=net,exit_ts=exit_ts,resolved_at=resolved)
        rows.append(r)
        day=datetime.fromtimestamp(t,IST).date()
        if today-timedelta(days=13)<=day<=today:days[day].append(r)
    recent_book=source.execute("SELECT seq,observed_ts FROM events WHERE symbol=? AND kind='book' ORDER BY seq DESC LIMIT 1",(c["symbol"],)).fetchone()
    reset=source.execute("SELECT MAX(seq) FROM events WHERE symbol=? AND kind='feed_reset'",(c["symbol"],)).fetchone()[0] or 0
    book_age=now-recent_book[1] if recent_book else None
    fresh=recent_book is not None and recent_book[0]>reset and 0<=book_age<=c["shadow"]["max_gap"]
    recent=summary([r for day,rs in days.items() if day>=today-timedelta(days=6) for r in rs])
    previous=summary([r for day,rs in days.items() if day<today-timedelta(days=6) for r in rs])
    return dict(schema_version=1,mode=MODE,symbol=c["symbol"],configuration_id=c["configuration_id"],
                campaign_id=meta["identity"],settings=c["shadow"],score_version=VERSION,checked_at=now,
                started_at=meta["started_at"],start_seq=meta["start_seq"],through_seq=meta["cursor"],source_head_seq=head,
                backlog=backlog,book_age_seconds=book_age,source_book_recent=bool(fresh),
                duplicate_records=meta["duplicates"],pre_start_records=meta["pre_start_records"],
                cumulative=summary(rows),model_groups=model_groups(rows),last_7_ist_days=recent,previous_7_ist_days=previous,comparison=comparison(recent,previous),
                days=[dict(day=day.isoformat(),summary=summary(rs)) for day,rs in sorted(days.items(),reverse=True)],
                recent=list(reversed(rows[-50:])),execution_enabled=False,live_probability=None,
                live_trading_ready=False,completeness_verified=False)


def step(c,now=None):
    cfg=validate_config(c["shadow"]);now=time.time() if now is None else now
    if not finite(now) or now<=0:raise ValueError("invalid monitor time")
    source_path=Path(c["recording"]["db"])
    ledger_path,report_path=paths(c)
    if not source_path.is_file():raise ValueError("recording journal not available")
    # Do not create a new unmanaged work directory ahead of the supervisor.
    if not ledger_path.parent.is_dir():raise ValueError("automation work directory must exist")
    with writer_lease(ledger_path):
        with closing(sqlite3.connect(source_path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as source:
            source.execute("BEGIN")
            head=source.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE symbol=?",(c["symbol"],)).fetchone()[0]
            with closing(sqlite3.connect(ledger_path,timeout=5)) as ledger:
                ledger.execute("PRAGMA synchronous=FULL")
                ledger.execute("BEGIN IMMEDIATE")
                # Never attach a new shadow schema to an unrelated existing database.
                tables={r[0] for r in ledger.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if tables and tables!={"shadow_meta","shadow_observations"}:raise ValueError("unrelated shadow ledger")
                init_ledger(ledger)
                saved=ledger.execute("SELECT value FROM shadow_meta WHERE id=1").fetchone()
                if saved:
                    meta=json.loads(saved[0])
                    if meta["identity"]!=campaign_identity(c):raise ValueError("campaign settings changed; choose a new campaign name")
                    if now<meta["last_checked"] or head<meta["cursor"]:raise ValueError("clock or source checkpoint regressed")
                    if (fingerprint(source,c["symbol"],meta["start_seq"])!=meta["start_fingerprint"] or
                        fingerprint(source,c["symbol"],meta["cursor"])!=meta["cursor_fingerprint"]):
                        raise ValueError("source checkpoint changed; choose a new reviewed campaign")
                    if ledger.execute("SELECT COUNT(*) FROM shadow_observations").fetchone()[0]!=meta["records"]:
                        raise ValueError("shadow ledger record count changed")
                else:
                    if tables:raise ValueError("shadow ledger has no campaign metadata")
                    meta=new_meta(source,c,now,head)
                backlog=ingest(source,ledger,c,meta,head,now)
                resolve(source,ledger,c,now)
                meta["last_checked"]=now
                ledger.execute("INSERT INTO shadow_meta VALUES(1,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value",(dump(meta),))
                result=report(source,ledger,c,meta,head,now,backlog)
                ledger.commit()
            # Keep the writer lease until report publication; a crash before this
            # point is recoverable from the committed ledger on the next step.
            write_json(report_path,result)
    return result


def validate_summary(s):
    for k in POLICIES:
        m=s[k]
        fields=("candidates","attempted","skipped_overlap","invalid","rejected_unscored","rejected_below_threshold",
                "pending","censored","complete","targets","stops","timeouts","positive_net")
        if any(not count(m[x]) for x in fields) or (m["candidates"]!=m["attempted"]+sum(m[x] for x in fields[2:6]) or
            m["attempted"]!=m["pending"]+m["censored"]+m["complete"] or
            m["complete"]!=m["targets"]+m["stops"]+m["timeouts"] or m["positive_net"]>m["complete"]):
            raise ValueError("invalid shadow counts")
        n=m["complete"]
        if n:
            if (not finite(m["total_net_points"]) or not finite(m["mean_net_points"]) or
                not math.isclose(m["mean_net_points"],m["total_net_points"]/n,abs_tol=1e-9) or m["observed_target_rate"]!=m["targets"]/n):
                raise ValueError("invalid shadow P&L")
        elif any(m[x] is not None for x in ("total_net_points","mean_net_points","observed_target_rate")):
            raise ValueError("unresolved outcomes have P&L")
    b,f=s["baseline"],s["filtered"]
    if (b["candidates"]!=f["candidates"] or b["rejected_unscored"] or b["rejected_below_threshold"] or
        b["invalid"]!=f["invalid"] or not count(s["scored"]) or s["scored"]>b["candidates"] or
        not count(s["common_attempts"]) or s["common_attempts"]>min(b["attempted"],f["attempted"])):
        raise ValueError("inconsistent policy counts")
    regimes=s["regime_counts"]
    if (not isinstance(regimes,dict) or any(k not in REGIMES|{"unknown"} or not count(v) for k,v in regimes.items()) or
        sum(regimes.values())!=b["candidates"] or b["candidates"]-regimes.get("unknown",0)!=s["scored"] or
        (not finite(s["mean_score"]) or not 0<=s["mean_score"]<=100 if s["scored"] else s["mean_score"] is not None)):
        raise ValueError("inconsistent regime and score counts")
    for k in ("baseline_only_rejected","baseline_only_overlap","newly_admitted"):
        d=s[k]
        if (any(not count(d[x]) for x in ("attempted","complete","pending","censored","positive","negative")) or
            d["attempted"]!=d["complete"]+d["pending"]+d["censored"] or d["positive"]+d["negative"]>d["complete"] or
            not finite(d["positive_points"]) or d["positive_points"]<0 or not finite(d["negative_points"]) or d["negative_points"]>0):
            raise ValueError("invalid difference counts")
    if (s["common_attempts"]+s["baseline_only_rejected"]["attempted"]+s["baseline_only_overlap"]["attempted"]!=b["attempted"] or
        s["common_attempts"]+s["newly_admitted"]["attempted"]!=f["attempted"]):
        raise ValueError("overlap reconciliation failed")


def read_report(path,symbol,*,configuration_id=None,now=None):
    result=dict(status="unavailable",execution_enabled=False)
    if path is None:return dict(result,status="not_configured")
    path=Path(path)
    if not path.exists() and not path.is_symlink():return dict(result,status="missing")
    now=time.time() if now is None else now
    try:
        r=read_object(path,max_bytes=2*1024*1024);flag_contract(r,MODE,symbol)
        cfg=validate_config(r["settings"])
        if configuration_id is not None and r["configuration_id"]!=configuration_id:
            return dict(result,status="configuration_mismatch")
        if (r["score_version"]!=VERSION or r["completeness_verified"] is not False or
            not isinstance(r["campaign_id"],str) or not re.fullmatch("[a-f0-9]{64}",r["campaign_id"]) or
            not all(finite(r[k]) for k in ("started_at","checked_at")) or not 0<r["started_at"]<=r["checked_at"]<=now or
            any(not count(r[k]) for k in ("start_seq","through_seq","source_head_seq","duplicate_records","pre_start_records")) or
            not r["start_seq"]<=r["through_seq"]<=r["source_head_seq"] or type(r["backlog"])!=bool or
            r["backlog"]!=(r["through_seq"]<r["source_head_seq"]) or type(r["source_book_recent"])!=bool or
            (r["book_age_seconds"] is not None and not finite(r["book_age_seconds"])) or
            (r["source_book_recent"] and (r["book_age_seconds"] is None or not 0<=r["book_age_seconds"]<=cfg["max_gap"]))):
            raise ValueError("invalid shadow report contract")
        for s in (r["cumulative"],r["last_7_ist_days"],r["previous_7_ist_days"]):validate_summary(s)
        if "model_groups" in r:
            groups=r["model_groups"]
            if not isinstance(groups,dict) or set(groups)-MODELS-{"unknown"}:raise ValueError("invalid model groups")
            for g in groups.values():validate_summary(g)
            for k in POLICIES:
                total=r["cumulative"][k]
                for f in ("candidates","attempted","skipped_overlap","invalid","rejected_unscored","rejected_below_threshold",
                          "pending","censored","complete","targets","stops","timeouts","positive_net"):
                    if sum(g[k][f] for g in groups.values())!=total[f]:raise ValueError("model count mismatch")
                if not math.isclose(math.fsum(g[k]["total_net_points"] or 0 for g in groups.values()),
                                    total["total_net_points"] or 0,rel_tol=1e-9,abs_tol=1e-8):
                    raise ValueError("model points mismatch")
        if comparison(r["last_7_ist_days"],r["previous_7_ist_days"])!=r["comparison"]:raise ValueError("comparison mismatch")
        if len(r["days"])>14 or len(r["recent"])>50 or r["cumulative"]["baseline"]["candidates"]>MAX_ROWS:
            raise ValueError("invalid report bounds")
        from datetime import date
        today=datetime.fromtimestamp(r["checked_at"],IST).date()
        prior=today+timedelta(days=1);week=[];previous=[]
        for day in r["days"]:
            d=date.fromisoformat(day["day"])
            if not today-timedelta(days=13)<=d<prior:raise ValueError("invalid day order")
            prior=d;validate_summary(day["summary"])
            if d>=today-timedelta(days=6):week.append(day["summary"])
            else:previous.append(day["summary"])
        for k in POLICIES:
            if (sum(x["summary"][k]["candidates"] for x in r["days"])>r["cumulative"][k]["candidates"] or
                any(sum(x[k][field] for x in group)!=r[key][k][field] for group,key in ((week,"last_7_ist_days"),(previous,"previous_7_ist_days")) for field in ("candidates","attempted","complete","pending","censored"))):
                raise ValueError("daily count mismatch")
        prior=r["through_seq"]+1
        for row in r["recent"]:
            seq=row["seq"];t=row["observed_ts"];state=row["outcome"]
            if (not count(seq) or not r["start_seq"]<seq<prior or not finite(t) or not r["started_at"]<=t<=r["checked_at"] or
                row["deadline"]!=t+cfg["horizon"]+2*cfg["max_gap"] or any(row[k] not in DECISIONS for k in POLICIES) or state not in OUTCOMES):
                raise ValueError("invalid recent record")
            prior=seq
            if ("attempted" in (row["baseline"],row["filtered"]))!=(state!="not_attempted"):raise ValueError
            if row["quality_status"]=="scored":
                if not finite(row["score"]) or not 0<=row["score"]<=100 or row["regime"] not in REGIMES:raise ValueError
            elif row["quality_status"]!="unavailable" or row["score"] is not None or row["regime"]!="unknown":raise ValueError
            if state in COMPLETE:
                if (not finite(row["net_points"]) or not finite(row["exit_ts"]) or
                    not t<row["exit_ts"]<=min(row["deadline"],r["checked_at"])):raise ValueError
            elif row["net_points"] is not None or row["exit_ts"] is not None:raise ValueError
            if state in ("pending","not_attempted"):
                if row["resolved_at"] is not None:raise ValueError
            elif not finite(row["resolved_at"]) or not t<=row["resolved_at"]<=r["checked_at"]:raise ValueError
        age=now-r["checked_at"]
        return dict(r,status="stale" if age>max(120,2*cfg["interval_seconds"]) else "ready",report_age_seconds=age)
    except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError,OSError):
        return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",required=True);p.add_argument("--expected-config-id");p.add_argument("--watch",action="store_true")
    a=p.parse_args()
    try:
        from automation_config import load
        c=load(a.config)
        if not c["shadow"]:raise ValueError("shadow service is not configured")
        if a.expected_config_id and c["configuration_id"]!=a.expected_config_id:raise ValueError("configuration changed; restart explicitly")
        while True:
            # The supervisor may start before the recorder initializes its schema.
            if a.watch and not Path(c["recording"]["db"]).is_file():
                time.sleep(c["shadow"]["interval_seconds"]);continue
            if load(a.config)["configuration_id"]!=c["configuration_id"]:
                raise ValueError("configuration changed; restart explicitly")
            r=step(c)
            print(json.dumps(dict(checked_at=r["checked_at"],through_seq=r["through_seq"],backlog=r["backlog"],
                                  candidates=r["cumulative"]["baseline"]["candidates"],execution_enabled=False)),flush=True)
            if not a.watch:break
            time.sleep(c["shadow"]["interval_seconds"])
    except KeyboardInterrupt:
        return
    except (OSError,ValueError,TypeError,KeyError,ArithmeticError,sqlite3.Error) as e:p.error(str(e))


if __name__=="__main__":main()
