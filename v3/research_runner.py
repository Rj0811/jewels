"""One-command, fixed-snapshot research bundle; no execution or live probability."""
import argparse
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile

import ablation
import audit
import calibration
import paper_replay
import walk_forward

REPORT_FILES = dict(audit="audit.json", walk_forward="walk.json",
                    ablation="ablation.json", paper="paper.json")


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024*1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path, data):
    # Publish individual files atomically; manifest is published last.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".report-", delete=False) as f:
        temp = Path(f.name)
        try:
            json.dump(data, f, indent=2, allow_nan=False)
            f.write("\n")
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def snapshot(source, destination, symbol):
    """Pin one source read transaction, including committed WAL rows."""
    uri = Path(source).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as src:
        src.execute("BEGIN")
        count, first, last = src.execute(
            "SELECT COUNT(*),MIN(seq),MAX(seq) FROM events WHERE symbol=?", (symbol,)
        ).fetchone()
        with closing(sqlite3.connect(destination)) as dst:
            src.backup(dst)
            # Internal copy uses a standalone DB, not source WAL/SHM files.
            dst.execute("PRAGMA journal_mode=DELETE")
    return dict(event_count=count, first_seq=first, last_seq=last,
                sha256=digest(destination))


def _check_inputs(symbol, tick, config, common, calibration_settings, paper_settings):
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("symbol required")
    if not all(math.isfinite(v) and v>0 for v in (tick, common["cadence"])):
        raise ValueError("invalid tick or cadence")
    walk_forward._settings(**{k:v for k,v in common.items() if k!="cadence"})
    calibration.check_settings(common["min_samples"],
                               calibration_settings["calibration_max_censor_rate"],
                               calibration_settings["calibration_min_folds"])
    cfg = paper_replay.parse_config(config)
    target, stop = paper_settings["target"], paper_settings["stop"]
    gap, latency = paper_settings["max_book_gap"], paper_settings["entry_latency"]
    if (not all(math.isfinite(v) and v>0 for v in (target, stop, gap))
            or gap>10 or not math.isfinite(latency) or not 0<=latency<5
            or type(paper_settings["min_closed"])!=int or paper_settings["min_closed"]<1):
        raise ValueError("invalid paper validation settings")
    cost = cfg["cost_per_unit"]/cfg["point_value"]
    if (target-cost)/(stop+cost)<2:
        raise ValueError("target, stop and static cost violate minimum net reward/risk of 2")


def _gate(value):
    return value is True


def _stage_summary(kind, report):
    result = dict(status="evaluated" if report.get("eligible") is True else "blocked",
                  gates={})
    if result["status"]=="blocked":
        result["reason"] = report.get("reason", "no eligible evaluation")
        return result
    if kind=="walk_forward":
        e=report["evaluation"]
        result["gates"] = dict(sample_minimum=_gate(e["sample_minimum_met"]),
                               calibration_minimum=_gate(e["calibration"]["overall"]["minimum_evidence_met"]))
        result["evaluated_folds"]=e["evaluated_folds"]
    elif kind=="ablation":
        e=report["evaluation"]
        result["gates"] = dict(all_policy_sample_minimum=all(
            _gate(p["evaluation"]["sample_minimum_met"]) for p in e["policies"].values()))
        result["evaluated_folds"]=e["evaluated_folds"]
    else:
        v=report["validation"]
        result["gates"]=dict(validation_complete=_gate(v["validation_complete"]),
                             sample_minimum=_gate(v["sample_minimum_met"]))
    return result


def run(path, out, symbol, tick, config, *, start, end, train_seconds, test_seconds,
        cost_points, target, stop, horizon=3600, max_gap=5, min_samples=100, cadence=5,
        calibration_max_censor_rate=.10, calibration_min_folds=3,
        entry_latency=.25, max_book_gap=5, min_closed=100, progress=None):
    """Create a new report directory; never overwrite prior evidence or input."""
    common=dict(start=start,end=end,train_seconds=train_seconds,test_seconds=test_seconds,
                cost_points=cost_points,horizon=horizon,max_gap=max_gap,min_samples=min_samples,cadence=cadence)
    cal=dict(calibration_max_censor_rate=calibration_max_censor_rate,
             calibration_min_folds=calibration_min_folds)
    paper=dict(target=target,stop=stop,entry_latency=entry_latency,
               max_book_gap=max_book_gap,min_closed=min_closed)
    _check_inputs(symbol,tick,config,common,cal,paper)
    out=Path(out)
    out.mkdir(parents=False,exist_ok=False)
    notify=progress or (lambda msg: None)
    manifest=dict(schema_version=1,mode="offline_research_bundle",symbol=symbol,
                  settings=dict(tick=tick,**common,**cal,**paper,paper_config=config),
                  execution_enabled=False,live_probability=None,completeness_verified=False,
                  stages={},files={})
    with tempfile.TemporaryDirectory(prefix=".snapshot-",dir=out) as tmp:
        frozen=Path(tmp)/"recording.sqlite"
        notify("Pinning a read-only recording snapshot")
        manifest["snapshot"]=snapshot(path,frozen,symbol)
        notify("Auditing recording")
        quality=audit.audit(frozen,symbol)
        manifest["stages"]["audit"]=dict(status="evaluated" if quality["basic_quality_check"] else "blocked",
            gates=dict(strict_quality=_gate(quality["basic_quality_check"])),
            reset_only_recoverable=bool(quality["sqlite_ok"] and set(quality["issues"])=={"unexpected_reset"}))
        def publish(kind, report):
            file=out/REPORT_FILES[kind]
            write_json(file,report)
            manifest["files"][kind]=dict(name=file.name,sha256=digest(file),bytes=file.stat().st_size)
        publish("audit",quality)
        jobs={
            "walk_forward":lambda:walk_forward.walk_forward(frozen,symbol,tick,**common,calibrate=True,**cal),
            "ablation":lambda:ablation.run(frozen,symbol,tick,**common),
            "paper":lambda:paper_replay.run(frozen,symbol,tick,config,start=start,end=end,cadence=cadence,**paper),
        }
        for kind, job in jobs.items():
            notify("Running "+kind)
            fallback=dict(symbol=symbol,eligible=False,audit=quality,execution_enabled=False,
                          live_probability=None,completeness_verified=False)
            try:
                report=job()
                if (report.get("symbol")!=symbol or report.get("audit")!=quality
                        or report.get("execution_enabled") is not False
                        or report.get("live_probability") is not None):
                    raise ValueError("stage disagrees with pinned audit or research-only contract")
                summary=_stage_summary(kind,report)
                # Serialization validation belongs to the stage; disk errors propagate.
                json.dumps(report,allow_nan=False)
            except Exception as exc:
                # Preserve independent reports while marking a failed stage explicitly.
                report=dict(fallback,reason="stage error: "+type(exc).__name__+": "+str(exc))
                summary=dict(status="error",gates={},reason=report["reason"])
            publish(kind,report)
            manifest["stages"][kind]=summary
    manifest["pipeline_completed"]=all(v["status"]!="error" for v in manifest["stages"].values())
    manifest["evidence_gates_met"]=bool(manifest["pipeline_completed"] and all(
        v["status"]=="evaluated" and v["gates"] and all(v["gates"].values())
        for v in manifest["stages"].values()))
    write_json(out/"manifest.json",manifest)
    return manifest


def bundle_paths(directory, symbol):
    """Resolve only a finalized bundle with matching report byte hashes."""
    root=Path(directory)
    with (root/"manifest.json").open(encoding="utf-8") as f:
        manifest=json.load(f)
    if (manifest.get("schema_version")!=1 or manifest.get("mode")!="offline_research_bundle"
            or manifest.get("symbol")!=symbol or manifest.get("execution_enabled") is not False
            or manifest.get("live_probability") is not None):
        raise ValueError("incompatible research manifest")
    paths={}
    for kind,name in REPORT_FILES.items():
        entry=manifest["files"][kind]
        path=root/name
        if (entry["name"]!=name or path.stat().st_size!=entry["bytes"]
                or digest(path)!=entry["sha256"]):
            raise ValueError("report differs from manifest: "+kind)
        paths[kind]=path
    return paths


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True)
    p.add_argument("--out",required=True,help="New report directory (must not exist)")
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--tick",type=float,required=True)
    p.add_argument("--config",required=True,help="Explicit paper account/contract JSON")
    for name in ("start","end","train-seconds","test-seconds","cost-points","target","stop"):
        p.add_argument("--"+name,type=float,required=True)
    for name,default in (("horizon",3600),("max-gap",5),("cadence",5),
                         ("calibration-max-censor-rate",.10),("entry-latency",.25),("max-book-gap",5)):
        p.add_argument("--"+name,type=float,default=default)
    for name,default in (("min-samples",100),("calibration-min-folds",3),("min-closed",100)):
        p.add_argument("--"+name,type=int,default=default)
    args=vars(p.parse_args())
    try:
        with open(args.pop("config"),encoding="utf-8") as f:
            config=json.load(f)
        result=run(args.pop("db"),config=config,progress=lambda msg:print(msg,file=sys.stderr,flush=True),**args)
    except (ValueError,TypeError,sqlite3.Error,OSError) as exc:
        p.error(str(exc))
    print(json.dumps(result,indent=2,allow_nan=False))
    raise SystemExit(0 if result["evidence_gates_met"] else 1 if result["pipeline_completed"] else 2)


if __name__=="__main__":
    main()
