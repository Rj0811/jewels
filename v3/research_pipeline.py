"""Opt-in scheduled offline candidate research from one bounded pinned SQLite copy."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import time
import uuid

from journal import writer_lease
from production_status import count, finite, flag_contract, read_object
from research_runner import digest, write_json
from quality_validation import MAX_CANDIDATES
from shadow_filter import load_candidates

MODE = "automated_candidate_research"
KINDS = ("quality-validation", "shadow-filter", "shadow-walk-forward", "strategy-allocation", "portfolio-risk")
ID = re.compile(r"run-[0-9a-f]{32}")
HASH = re.compile(r"[0-9a-f]{64}")
MAX_STATUS = 1024*1024
MAX_REPORT = 16*1024*1024
SCHEDULE_KEYS = {"interval_seconds", "window_step_seconds", "lookback_seconds", "lag_seconds",
                 "train_seconds", "test_seconds", "horizon", "max_gap", "cost_points",
                 "min_valid_candidates", "min_scored_candidates", "min_book_span_fraction",
                 "min_evidence_folds", "max_attempts", "max_snapshot_bytes", "plans"}
PLAN_KEYS = {"quality-validation", "shadow-filter", "strategy-allocation", "portfolio-risk"}


def settings(c, start, end):
    common = dict(start=start, end=end, horizon=c["horizon"], max_gap=c["max_gap"], cost_points=c["cost_points"])
    split = dict(common, cutoff=start+c["train_seconds"])
    rolling = dict(common, train_seconds=c["train_seconds"], test_seconds=c["test_seconds"],
                   min_evidence_folds=c["min_evidence_folds"])
    return common, split, rolling


def validate_config(c):
    import quality_validation as quality
    import shadow_filter as shadow
    import shadow_walk_forward as walk
    import strategy_allocation as allocation
    import portfolio_risk as portfolio
    if not isinstance(c, dict) or set(c) != SCHEDULE_KEYS:
        raise ValueError("explicit candidate research schedule required")
    for k in ("interval_seconds","window_step_seconds","lookback_seconds","lag_seconds","train_seconds",
              "test_seconds","min_valid_candidates","min_scored_candidates","min_evidence_folds",
              "max_attempts","max_snapshot_bytes"):
        if type(c[k]) != int or c[k] < 1:
            raise ValueError("invalid pipeline " + k)
    if (c["interval_seconds"] < 300 or c["window_step_seconds"] < c["interval_seconds"]
            or c["lookback_seconds"] > 31*86400 or c["lag_seconds"] < 60
            or c["min_scored_candidates"] > c["min_valid_candidates"] or c["min_valid_candidates"] > MAX_CANDIDATES
            or not 1 <= c["max_attempts"] <= 5 or not 1024*1024 <= c["max_snapshot_bytes"] <= 20*1024**3
            or not finite(c["min_book_span_fraction"]) or not 0 < c["min_book_span_fraction"] <= 1):
        raise ValueError("invalid pipeline schedule, evidence or snapshot bounds")
    p = c["plans"]
    if not isinstance(p, dict) or set(p) != PLAN_KEYS:
        raise ValueError("explicit four pipeline plans required")
    if not isinstance(p["quality-validation"], dict) or set(p["quality-validation"]) != {"min_complete","max_censor_rate"}:
        raise ValueError("invalid quality plan")
    shadow.validate_plan(p["shadow-filter"])
    allocation.validate_plan(p["strategy-allocation"])
    portfolio.validate_plan(p["portfolio-risk"])
    common, split, rolling = settings(c, 1, 1+c["lookback_seconds"])
    quality.validate_settings(dict(split, **p["quality-validation"]))
    shadow.validate_settings(split,p["shadow-filter"])
    walk.fold_plan(rolling,p["shadow-filter"])
    allocation.fold_plan(rolling,p["strategy-allocation"])
    portfolio.validate_settings(common)
    if c["lag_seconds"] < c["horizon"]+2*c["max_gap"]:
        raise ValueError("pipeline lag must cover label horizon")
    return c


def preflight(db, symbol, c, common):
    a,b=common["start"],common["end"]
    n, first, last = db.execute(
        "SELECT COUNT(*),MIN(observed_ts),MAX(observed_ts) FROM events "
        "WHERE symbol=? AND kind='book' AND observed_ts>=? AND observed_ts<?",(symbol,a,b)).fetchone()
    raw = db.execute("SELECT COUNT(*) FROM events WHERE symbol=? AND kind='candidate' AND observed_ts>=? AND observed_ts<?",
                     (symbol,a,b)).fetchone()[0]
    span=(last-first)/(b-a) if n else 0
    size=db.execute("PRAGMA page_count").fetchone()[0]*db.execute("PRAGMA page_size").fetchone()[0]
    result=dict(book_observations=n,first_book=first,last_book=last,book_span_fraction=span,
                raw_candidates=raw,valid_candidates=None,scored_candidates=None,snapshot_bytes=size,
                completeness_verified=False)
    if raw>MAX_CANDIDATES:
        return dict(result,status="blocked",reason="candidate_limit_exceeded")
    if size>c["max_snapshot_bytes"]:
        return dict(result,status="blocked",reason="snapshot_size_limit")
    if span<c["min_book_span_fraction"] or raw<c["min_valid_candidates"]:
        return dict(result,status="waiting",reason="insufficient_book_span_or_candidates")
    candidates,prefix,duplicates=load_candidates(db,symbol,common)
    valid=sum(x["candidate"] is not None for x in candidates)
    scored=sum(x["quality"]["status"]=="scored" for x in candidates)
    result.update(valid_candidates=valid,scored_candidates=scored,duplicate_records=duplicates,through_seq=prefix)
    if valid<c["min_valid_candidates"] or scored<c["min_scored_candidates"]:
        return dict(result,status="waiting",reason="insufficient_unique_or_scored_candidates")
    return dict(result,status="ready",reason=None)


def source_identity(c):
    r=c["recording"]
    contract=dict(symbol=c["symbol"],db=str(Path(r["db"]).resolve()),
                  settings={k:r.get(k) for k in ("tick","target","stop","cost_points","historical_bootstrap")})
    return hashlib.sha256(json.dumps(contract,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def make_snapshot(source, dest, symbol, c, common):
    """Preflight and backup use the same read transaction. Waiting does not copy the DB."""
    with closing(sqlite3.connect(Path(source).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("BEGIN")
        pre=preflight(db,symbol,c,common)
        if pre["status"]!="ready":
            return pre,None
        if shutil.disk_usage(dest.parent).free < pre["snapshot_bytes"]+len(KINDS)*MAX_REPORT:
            return dict(pre,status="blocked",reason="insufficient_snapshot_disk_space"),None
        with closing(sqlite3.connect(dest)) as out:
            db.backup(out)
            out.execute("PRAGMA journal_mode=DELETE")
            if out.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
                raise ValueError("pinned backup integrity failed")
            prefix=out.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE symbol=?",(symbol,)).fetchone()[0]
            from forward_shadow import fingerprint
            checkpoint=fingerprint(out,symbol,prefix)
            if prefix!=pre["through_seq"]:
                raise ValueError("pinned prefix mismatch")
    return pre,dict(sha256=digest(dest),through_seq=prefix,bytes=dest.stat().st_size,checkpoint=checkpoint)


def study(kind, db, symbol, c, common, split, rolling):
    import quality_validation as quality
    import shadow_filter as shadow
    import shadow_walk_forward as walk
    import strategy_allocation as allocation
    import portfolio_risk as portfolio
    p=c["plans"]
    if kind=="quality-validation":
        return quality.run(db,symbol,dict(split,**p[kind])),quality.read_report
    if kind=="shadow-filter":
        return shadow.run(db,symbol,split,p[kind]),shadow.read_report
    if kind=="shadow-walk-forward":
        return walk.run(db,symbol,rolling,p["shadow-filter"]),walk.read_report
    if kind=="strategy-allocation":
        return allocation.run(db,symbol,rolling,p[kind]),allocation.read_report
    if kind=="portfolio-risk":
        return portfolio.run(db,symbol,common,p[kind]),portfolio.read_report
    raise ValueError("unknown study")


def summary(kind, r):
    """Evidence gates remain model specific; never conflate report presence with readiness."""
    if kind=="quality-validation":
        m=r["summary"]["holdout"]["overall"]
        return dict(evidence=m["evidence_minimum_met"],complete=m["complete"],metric=m["mean_net_points"],
                    metric_name="holdout_mean_net_points")
    e=r["evaluation"]
    if kind=="shadow-filter":
        m=e["holdout_selected"]
        return dict(evidence=e["holdout_comparison"]["evidence_minimum_met"] and e["selection"]["selected"]!="baseline",
                    complete=m["complete"],metric=m["mean_net_points"],metric_name="selected_holdout_mean_net_points")
    if kind in ("shadow-walk-forward","strategy-allocation"):
        m=e["summary"]
        selected=m["pooled_holdout"]["selected"]
        return dict(evidence=m["minimum_threshold_evidence_folds_met"] if kind=="shadow-walk-forward" else m["minimum_allocation_evidence_folds_met"],
                    complete=selected["complete"],metric=selected["mean_net_points"],metric_name="pooled_holdout_mean_net_points")
    scenarios=e["scenarios"]
    return dict(evidence=all(v["metrics"]["evidence_minimum_met"] for v in scenarios.values()),
                complete=None,metric=None,metric_name=None,
                scenarios={k:dict(complete=v["metrics"]["complete"],return_fraction=v["metrics"]["return_fraction"],
                                   evidence=v["metrics"]["evidence_minimum_met"]) for k,v in scenarios.items()})


def safe_dir(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("invalid pipeline directory")
    return root


def valid_entry(entry):
    if (not isinstance(entry,dict) or not ID.fullmatch(entry["run_id"]) or not all(finite(entry[k]) for k in ("start","end","completed_at"))
            or not 0<entry["start"]<entry["end"]<=entry["completed_at"] or not HASH.fullmatch(entry["snapshot"]["sha256"])
            or not count(entry["snapshot"]["through_seq"]) or set(entry["reports"])!=set(KINDS)):
        raise ValueError("invalid history entry")
    for meta in entry["reports"].values():
        if not HASH.fullmatch(meta["sha256"]) or type(meta["bytes"])!=int or not 0<meta["bytes"]<=MAX_REPORT:
            raise ValueError("invalid report metadata")
        m=meta["summary"]
        if type(m["evidence"])!=bool or (m["complete"] is not None and not count(m["complete"])) or (m["metric"] is not None and not finite(m["metric"])):
            raise ValueError("invalid evidence summary")
    return entry


def load_status(root,symbol,configuration_id=None):
    path=root/"status.json"
    if not path.exists() and not path.is_symlink():
        return None
    r=read_object(path,max_bytes=MAX_STATUS)
    flag_contract(r,MODE,symbol)
    if not HASH.fullmatch(r["configuration_id"]):
        raise ValueError("invalid configuration identity")
    if configuration_id is not None and r["configuration_id"]!=configuration_id:
        return None
    if (r["status"] not in ("running","waiting","blocked","failed","complete") or not finite(r["checked_at"])
            or not 0<r["start"]<r["end"]<=r["checked_at"] or type(r["attempt"])!=int or not 0<=r["attempt"]<=5
            or type(r["window_step_seconds"])!=int or r["window_step_seconds"]<300 or type(r["lag_seconds"])!=int
            or type(r["interval_seconds"])!=int or r["interval_seconds"]<300 or type(r["max_attempts"])!=int
            or not 1<=r["max_attempts"]<=5 or len(r["history"])>30):
        raise ValueError("invalid pipeline status")
    seen=set()
    for entry in r["history"]:
        valid_entry(entry)
        if entry["run_id"] in seen or entry["completed_at"]>r["checked_at"]:
            raise ValueError("invalid history chronology")
        seen.add(entry["run_id"])
    return r


def manifest(root, symbol, ident, entry):
    folder=safe_dir(root/entry["run_id"])
    m=read_object(folder/"manifest.json",max_bytes=MAX_STATUS)
    flag_contract(m,MODE,symbol)
    if m["configuration_id"]!=ident or m["entry"]!=entry:
        raise ValueError("manifest mismatch")
    return folder


def checked_report(folder,kind,entry):
    path=folder/(kind+".json")
    meta=entry["reports"][kind]
    if path.is_symlink() or not path.is_file() or path.stat().st_size!=meta["bytes"] or digest(path)!=meta["sha256"]:
        raise ValueError("published report integrity failed")
    return path


def run(c,now=None):
    """Run one finite candidate research job. A failed batch never replaces the published set."""
    realtime=now is None
    now=time.time() if realtime else now
    p=c.get("research_pipeline")
    if p is None:
        return dict(status="not_configured",execution_enabled=False)
    validate_config(p)
    end=int((now-p["lag_seconds"])//p["window_step_seconds"]*p["window_step_seconds"])
    start=end-p["lookback_seconds"]
    if start<=0:
        raise ValueError("invalid scheduled window")
    base=c["work_dir"]
    base.mkdir(parents=True,exist_ok=True)
    root=base/"candidate-research"
    root.mkdir(exist_ok=True)
    safe_dir(base);safe_dir(root)
    symbol,ident=c["symbol"],c["configuration_id"]
    with writer_lease(root/"pipeline"):
        prior=load_status(root,symbol,ident)
        if prior and (end<prior["end"] or now<prior["checked_at"]):
            return dict(status="clock_regressed",execution_enabled=False)
        same=prior is not None and prior["end"]==end
        history=prior["history"] if prior else []
        if same and prior["status"]=="complete":
            try:
                folder=manifest(root,symbol,ident,history[0])
                for kind in KINDS:checked_report(folder,kind,history[0])
                return dict(status="already_complete",execution_enabled=False)
            except (OSError,ValueError,KeyError,TypeError,IndexError):
                pass # New immutable batch, never edit corrupt archived files.
        attempts=prior["attempt"] if same and prior["status"] in ("failed","running") else 0
        if attempts>=p["max_attempts"]:
            return dict(status="retry_limit",execution_enabled=False)
        status=dict(schema_version=1,mode=MODE,symbol=symbol,configuration_id=ident,
                    checked_at=now,start=start,end=end,window_step_seconds=p["window_step_seconds"],
                    interval_seconds=p["interval_seconds"],lag_seconds=p["lag_seconds"],max_attempts=p["max_attempts"],
                    status="running",attempt=attempts+1,stage="snapshot",preflight=None,history=history,
                    reason=None,execution_enabled=False,live_probability=None,live_trading_ready=False,
                    completeness_verified=False)
        def publish(**changes):
            status.update(changes)
            # For repeatable historical tests, maintain the supplied clock; in
            # production, real completion and failure times are measured.
            status["checked_at"]=max(now,time.time()) if realtime else now
            write_json(root/"status.json",status)
        publish()
        common,split,rolling=settings(p,start,end)
        try:
            with tempfile.TemporaryDirectory(prefix=".pending-",dir=root) as tmp:
                pending=Path(tmp)
                db=pending/"snapshot.sqlite"
                pre,snap=make_snapshot(c["recording"]["db"],db,symbol,p,common)
                status["preflight"]=pre
                if pre["status"]!="ready":
                    publish(status=pre["status"],stage="preflight",attempt=0,reason=pre["reason"])
                    return dict(status=pre["status"],reason=pre["reason"],execution_enabled=False)
                reports={}
                for kind in KINDS:
                    publish(stage=kind)
                    report,reader=study(kind,db,symbol,p,common,split,rolling)
                    if report["through_seq"]!=snap["through_seq"]:
                        raise ValueError("study prefix mismatch")
                    path=pending/(kind+".json")
                    write_json(path,report)
                    if path.stat().st_size>MAX_REPORT:
                        raise ValueError("study report too large")
                    verified=reader(path,symbol)
                    if verified.get("status")!="ready" or verified.get("through_seq")!=snap["through_seq"]:
                        raise ValueError("study verification failed")
                    reports[kind]=dict(sha256=digest(path),bytes=path.stat().st_size,summary=summary(kind,verified))
                db.unlink()
                run_id="run-"+uuid.uuid4().hex
                entry=dict(run_id=run_id,start=start,end=end,completed_at=max(now,time.time()) if realtime else now,
                           snapshot=snap,reports=reports,source_identity=source_identity(c))
                valid_entry(entry)
                write_json(pending/"manifest.json",dict(schema_version=1,mode=MODE,symbol=symbol,configuration_id=ident,
                            entry=entry,execution_enabled=False,live_probability=None,live_trading_ready=False))
                pending.rename(root/run_id)
                publish(status="complete",stage="published",reason=None,history=[entry,*history][:30])
                return dict(status="complete",run_id=run_id,execution_enabled=False)
        except (OSError,ValueError,TypeError,KeyError,ArithmeticError,sqlite3.Error) as exc:
            publish(status="failed",reason=type(exc).__name__)
            return dict(status="failed",stage=status["stage"],reason=type(exc).__name__,execution_enabled=False)


def read_status(base,symbol,configuration_id=None,now=None):
    unavailable=dict(status="unavailable",execution_enabled=False)
    if base is None:
        return dict(unavailable,status="not_configured")
    root=Path(base)/"candidate-research"
    if not root.exists() and not root.is_symlink():
        return dict(unavailable,status="not_configured")
    try:
        safe_dir(Path(base));safe_dir(root)
        r=load_status(root,symbol,configuration_id)
        if r is None:
            return dict(unavailable,status="not_configured")
        now=time.time() if now is None else now
        if r["checked_at"]>now:
            return unavailable
        latest=r["history"][0] if r["history"] else None
        freshness="missing"
        if latest:
            try:
                folder=manifest(root,symbol,r["configuration_id"],latest)
                for kind in KINDS:checked_report(folder,kind,latest)
                freshness="stale" if now-latest["end"]>r["lag_seconds"]+r["window_step_seconds"]+r["interval_seconds"] else "current"
            except (ValueError,OSError,KeyError,TypeError):
                freshness="unavailable"
        return dict(r,latest=latest if freshness!="unavailable" else None,freshness=freshness,
                    retry_exhausted=r["status"] in ("failed","running") and r["attempt"]>=r["max_attempts"],
                    last_update_age_seconds=now-r["checked_at"])
    except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError,OSError):
        return unavailable


def report_path(base,symbol,configuration_id,kind):
    """Fixed managed path with manifest/hash validation; no caller-controlled path."""
    if base is None or kind not in KINDS:
        return None
    root=Path(base)/"candidate-research"
    try:
        safe_dir(Path(base));safe_dir(root)
        r=load_status(root,symbol,configuration_id)
        if r is None or not r["history"]:
            return None
        entry=r["history"][0]
        folder=manifest(root,symbol,r["configuration_id"],entry)
        return checked_report(folder,kind,entry)
    except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError,OSError):
        return None
