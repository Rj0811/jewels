"""Research evidence qualification against explicit, predeclared criteria; never execution."""
import argparse
from dataclasses import asdict
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import time

from forward_supervisor import experiment_id,forward_report
from paper_replay import parse_config
from performance import closed_metrics,observed_day_metrics
from research_runner import REPORT_FILES,write_json
from research_policies import POLICIES
from regime_attribution import REGIMES

# Thresholds are intentionally mandatory. No investment/performance defaults.
SCHEMA={
    "walk":dict(min_completed="count",min_folds="count",min_target_rate_lower="fraction",
                max_censor_rate="fraction",min_expectancy_points="nonnegative",
                min_profit_factor="positive",max_drawdown_points="nonnegative",
                min_positive_fold_fraction="fraction"),
    "calibration":dict(min_scored="count",min_forecast_coverage="fraction",
                       max_brier="fraction",max_ece="fraction"),
    "regime":dict(required_regimes="regimes",min_completed="count",
                  min_expectancy_points="nonnegative",max_unknown_fraction="fraction"),
    "paper":dict(min_closed="count",min_observed_days="count",min_target_rate="fraction",
                 min_expectancy_points="nonnegative",min_profit_factor="positive",
                 max_drawdown_account_units="nonnegative",min_positive_day_fraction="fraction",
                 min_objective_day_fraction="fraction")
}


def number(v):
    return isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v)


def check_thresholds(config):
    if not isinstance(config,dict) or set(config)!=set(SCHEMA):
        raise ValueError("explicit walk, calibration, regime and paper thresholds required")
    for section,fields in SCHEMA.items():
        values=config[section]
        if not isinstance(values,dict) or set(values)!=set(fields):
            raise ValueError("missing or unknown criteria: "+section)
        for k,kind in fields.items():
            v=values[k]
            if kind=="regimes":
                good=(isinstance(v,list) and bool(v) and all(isinstance(x,str) and x in REGIMES[:-1] for x in v)
                      and len(set(v))==len(v))
            elif kind=="count":
                good=type(v)==int and v>=1
            else:
                good=number(v) and (0<=v<=1 if kind=="fraction" else v>0 if kind=="positive" else v>=0)
            if not good:
                raise ValueError("invalid criterion: "+section+"."+k)
    return config


def _bytes(path,limit):
    with Path(path).open("rb") as f:
        raw=f.read(limit+1)
    if len(raw)>limit:
        raise ValueError("oversized file: "+Path(path).name)
    return raw


def _json(raw):
    def invalid(value):
        raise ValueError("nonfinite JSON value")
    data=json.loads(raw,parse_constant=invalid)
    json.dumps(data,allow_nan=False)
    return data


def _safe(data,symbol):
    return (isinstance(data,dict) and data.get("symbol")==symbol
            and data.get("execution_enabled") is False and data.get("live_probability") is None)


def load_bundle(directory,symbol):
    """Verify exactly the bytes consumed; no arbitrary manifest paths."""
    root=Path(directory)
    raw=_bytes(root/"manifest.json",1024*1024)
    m=_json(raw)
    if (not _safe(m,symbol) or m.get("schema_version")!=1
            or m.get("mode")!="offline_research_bundle"):
        raise ValueError("incompatible bundle manifest")
    reports={}
    for kind,name in REPORT_FILES.items():
        entry=m["files"][kind]
        data=_bytes(root/name,64*1024*1024)
        if (entry["name"]!=name or entry["bytes"]!=len(data)
                or entry["sha256"]!=hashlib.sha256(data).hexdigest()):
            raise ValueError("report differs from manifest: "+kind)
        reports[kind]=_json(data)
        if not _safe(reports[kind],symbol):
            raise ValueError("unsafe or mismatched report: "+kind)
    if any(reports[k]["audit"]!=reports["audit"] for k in ("walk_forward","ablation","paper")):
        raise ValueError("reports disagree on the recording audit")
    return m,reports,hashlib.sha256(raw).hexdigest()


class Gates:
    def __init__(self):
        self.rows=[]
    def check(self,name,actual,op,threshold):
        valid=type(actual)==bool if op=="is" else number(actual)
        passed=valid and (actual is threshold if op=="is" else actual>=threshold if op==">=" else actual<=threshold)
        self.rows.append(dict(criterion=name,actual=actual,operator=op,threshold=threshold,
                              status="pass" if passed else "fail" if valid else "insufficient"))
    def missing(self,name):
        self.rows.append(dict(criterion=name,actual=None,operator="is",threshold=True,status="insufficient"))
    def result(self,metrics=None):
        status="pass" if self.rows and all(r["status"]=="pass" for r in self.rows) else (
            "fail" if any(r["status"]=="fail" for r in self.rows) else "insufficient")
        return dict(status=status,gates=self.rows,metrics=metrics or {})


def _ratio(n,d):
    return n/d if d else None


def _counts(m):
    n,c,x,t,s,u=(m[k] for k in ("total","complete","censored","targets","stops","timeouts"))
    if (any(type(v)!=int or v<0 for v in (n,c,x,t,s,u)) or n!=c+x or c!=t+s+u):
        raise ValueError("inconsistent outcome counts")
    return n,c,x,t


def _walk(report,thresholds,settings):
    g=Gates()
    if report.get("eligible") is not True:
        g.missing("eligible walk-forward")
        return g.result(),None
    e=report["evaluation"]
    if (e["mode"]!="fixed_policy_walk_forward" or e["pooled_development"] is not False
            or e["policy_fitted"] is not False or e["execution_enabled"] is not False or e["live_probability"] is not None
            or any(e[k]!=settings[k] for k in ("start","end","train_seconds","test_seconds","horizon","max_gap","cost_points","min_samples"))):
        raise ValueError("walk-forward settings or mode mismatch")
    m=e["out_of_sample"]["overall"]
    n,c,x,t=_counts(m)
    folds=e["folds"]
    planned=e["planned_folds"]
    if (type(planned)!=int or not 1<=planned<=1000 or len(folds)!=planned
            or planned!=math.floor((settings["end"]-settings["start"]-settings["train_seconds"])/settings["test_seconds"])):
        raise ValueError("invalid fold plan")
    evaluated=[f for f in folds if f["status"]=="evaluated"]
    if len(evaluated)!=e["evaluated_folds"]:
        raise ValueError("fold count mismatch")
    for i,f in enumerate(folds):
        start=settings["start"]+i*settings["test_seconds"]
        mid=start+settings["train_seconds"]
        end=mid+settings["test_seconds"]
        if (f["index"]!=i+1 or f["development_start"]!=start or f["holdout_start"]!=mid or f["holdout_end"]!=end):
            raise ValueError("fold boundaries mismatch")
    sums=[_counts(f["holdout"]["overall"]) for f in evaluated]
    if tuple(sum(row[i] for row in sums) for i in range(4))!=(n,c,x,t):
        raise ValueError("pooled counts do not match holdouts")
    positive=sum(number(f["holdout"]["overall"]["completed_net_points"]) and f["holdout"]["overall"]["completed_net_points"]>0 for f in evaluated)
    coverage=all(f["holdout"]["uncovered_span_seconds"]<=1e-6 and f["development"]["uncovered_span_seconds"]<=1e-6 for f in evaluated)
    metrics=dict(completed=c,censored=x,targets=t,target_rate_completed=_ratio(t,c),
                 target_rate_lower_all_attempts=_ratio(t,n),censor_rate=_ratio(x,n),
                 expectancy_points=m["mean_net_points"],profit_factor=m["profit_factor"],
                 drawdown_points=m["completed_max_drawdown_points"],evaluated_folds=len(evaluated),
                 planned_folds=planned,positive_fold_fraction=_ratio(positive,planned),
                 wilson_interval_iid_only=m.get("wilson_interval_iid_only"))
    g.check("native sample gate",e["sample_minimum_met"],"is",True)
    g.check("all planned folds evaluated",len(evaluated)==planned,"is",True)
    g.check("recorded span coverage",coverage and bool(evaluated),"is",True)
    for name,key,op in (("completed","min_completed",">="),("evaluated_folds","min_folds",">="),
        ("target_rate_lower_all_attempts","min_target_rate_lower",">="),("censor_rate","max_censor_rate","<="),
        ("expectancy_points","min_expectancy_points",">="),("profit_factor","min_profit_factor",">="),
        ("drawdown_points","max_drawdown_points","<="),("positive_fold_fraction","min_positive_fold_fraction",">=")):
        g.check(name,metrics[name],op,thresholds[key])
    return g.result(metrics),e


def _calibration(e,thresholds):
    g=Gates()
    if not e or "calibration" not in e:
        g.missing("calibration report")
        return g.result()
    cal=e["calibration"]
    m=cal["overall"]
    if (cal.get("research_only") is not True or cal.get("execution_enabled") is not False
            or cal.get("live_probability") is not None or m["attempted"]!=e["out_of_sample"]["overall"]["total"]):
        raise ValueError("incompatible calibration report")
    metrics={k:m[k] for k in ("scored","forecast_coverage","scoring_coverage","brier_score","expected_calibration_error")}
    metrics["paired_brier_skill"]=m["paired_baseline"]["brier_skill"]
    g.check("native calibration evidence",m["minimum_evidence_met"],"is",True)
    for name,key,op in (("scored","min_scored",">="),("forecast_coverage","min_forecast_coverage",">="),
        ("brier_score","max_brier","<="),("expected_calibration_error","max_ece","<=")):
        g.check(name,metrics[name],op,thresholds[key])
    return g.result(metrics)


def _regime(e,thresholds):
    g=Gates()
    if not e:
        g.missing("regime attribution")
        return g.result()
    group=e["out_of_sample"]["regime_performance"]
    buckets=group["by_regime"]
    totals={name:_counts(m)[0] for name,m in buckets.items()}
    n=e["out_of_sample"]["overall"]["total"]
    if set(buckets)-set(REGIMES) or sum(totals.values())!=n:
        raise ValueError("regime totals do not match holdout")
    unknown=_ratio(totals.get("unknown",0),n)
    g.check("regime snapshots tracked",group["snapshot_coverage_tracked"],"is",True)
    g.check("unknown attempt fraction",unknown,"<=",thresholds["max_unknown_fraction"])
    metrics={}
    for name in thresholds["required_regimes"]:
        m=buckets.get(name,{})
        g.check(name+" completed",m.get("complete"),">=",thresholds["min_completed"])
        g.check(name+" expectancy",m.get("mean_net_points"),">=",thresholds["min_expectancy_points"])
    for name,m in buckets.items():
        metrics[name]={k:m[k] for k in ("complete","censored","mean_net_points","observed_target_rate")}
    return g.result(dict(unknown_attempt_fraction=unknown,by_regime=metrics))


def _ablation(report,e):
    g=Gates()
    if not e or report.get("eligible") is not True:
        g.missing("matched ablation report")
        return g.result()
    a=report["evaluation"]
    if (a["mode"]!="fixed_policy_baselines_and_ablations" or a["execution_enabled"] is not False
            or a["live_probability"] is not None):
        raise ValueError("incompatible comparison report")
    p=a["policies"]
    g.check("all prescribed policies present",set(p)==set(POLICIES),"is",True)
    full=p.get("full",{}).get("evaluation",{})
    matched=(full.get("out_of_sample")==e["out_of_sample"] and all(full.get(k)==e[k] for k in
             ("start","end","train_seconds","test_seconds","horizon","max_gap","cost_points","evaluated_folds")))
    g.check("full-policy holdout agrees",matched,"is",True)
    return g.result(dict(versus_full={k:v.get("versus_full") for k,v in p.items() if k!="full"}))


def _paper_gates(g,metrics,t):
    for name,key,op in (("closed_trades","min_closed",">="),("observed_book_days","min_observed_days",">="),
        ("target_rate","min_target_rate",">="),("mean_net_points","min_expectancy_points",">="),
        ("profit_factor_account_units","min_profit_factor",">="),("closed_equity_drawdown_account_units","max_drawdown_account_units","<="),
        ("positive_day_fraction","min_positive_day_fraction",">="),("objective_day_fraction","min_objective_day_fraction",">=")):
        g.check(name,metrics[name],op,t[key])
    g.check("exits only on observed days",metrics["exits_on_unobserved_days"]==0,"is",True)


def _offline_paper(report,settings,t):
    g=Gates()
    if report.get("eligible") is not True:
        g.missing("eligible offline paper validation")
        return g.result()
    if report.get("exit_policy_id") is not None:
        raise ValueError("managed exit experiment requires separate qualification")
    if report.get("event_calendar_id") is not None:
        raise ValueError("calendar-filtered paper experiment requires separate qualification")
    if (report["mode"]!="offline_depth_paper_validation" or any(report[k]!=settings[k] for k in
            ("start","end","target","stop","cadence","max_book_gap"))
            or report["entry_latency_seconds"]!=settings["entry_latency"] or report["tick_size"]!=settings["tick"]):
        raise ValueError("offline paper settings mismatch")
    cfg=parse_config(settings["paper_config"])
    if report["assumptions"]!=dict(cfg,limits=asdict(cfg["limits"])):
        raise ValueError("offline paper account assumptions mismatch")
    v=report["validation"]
    metrics=closed_metrics(v["closed_positions"])
    p=v["performance"]
    metrics.update(observed_day_metrics(p["daily_observations"],p["objective_points"]))
    if metrics["closed_trades"]!=p["closed_trades"] or metrics["closed_trades"]!=sum(d["closed_trades"] for d in p["daily_observations"]):
        raise ValueError("offline paper closed counts mismatch")
    g.check("native validation complete",v["validation_complete"],"is",True)
    g.check("native sample gate",v["sample_minimum_met"],"is",True)
    g.check("no unresolved exposure",v["halt"] is None and v["open_position"] is None,"is",True)
    _paper_gates(g,metrics,t)
    return g.result(metrics)


def _expected_experiment(settings):
    c=parse_config(settings["paper_config"])
    spec={k:c[k] for k in ("point_value","quantity_step","min_quantity","max_quantity","cost_per_unit")}
    return experiment_id(initial=c["equity"],spec=spec,limits=asdict(c["limits"]),
        linear_fee_rate=c.get("linear_fee_rate"),slippage_points=c["slippage_points"],
        exit_latency_seconds=c["exit_latency_seconds"],tick=settings["tick"],target=settings["target"],
        stop=settings["stop"],entry_latency_seconds=settings["entry_latency"],max_book_gap=settings["max_book_gap"])


def _forward(report,settings,t,offline_last):
    g=Gates()
    if report is None:
        g.missing("separate forward paper journal")
        return g.result()
    sessions=report["sessions"]
    q=report["audit"]
    metrics=report["qualification_metrics"]
    g.check("forward audit without non-reset issues",bool(q["sqlite_ok"] and q["counts"].get("book")
        and q["counts"].get("trade") and not (set(q["issues"])-{"unexpected_reset"})),"is",True)
    g.check("all sessions cleanly closed",bool(sessions) and all(s.get("clean_end") is True
        and s["recovered_open_position"] is False and s["prior_session_unclosed"] is False for s in sessions),"is",True)
    g.check("no durable halt or open position",report["supervisor"]["status"]=="stopped" and report["open_position"] is None,"is",True)
    g.check("all paper records in confirmed sessions",report["paper_events_outside_confirmed_sessions"]==0,"is",True)
    g.check("session event integrity",not report.get("session_integrity_issues",[]),"is",True)
    # Separate later observation window, not an independent statistical sample guarantee.
    g.check("forward sessions after frozen offline recording",bool(sessions) and number(offline_last) and all(s["started_at"]>max(settings["end"],offline_last) for s in sessions),"is",True)
    g.check("nominal forward cadence matches replay",settings["cadence"]==5,"is",True)
    expected=_expected_experiment(settings)
    g.check("same account and simulator assumptions",bool(sessions) and all(s["experiment_id"]==expected for s in sessions),"is",True)
    _paper_gates(g,metrics,t)
    return g.result(metrics)


def qualify(directory,symbol,thresholds,forward_db=None):
    t=check_thresholds(thresholds)
    m,reports,digest=load_bundle(directory,symbol)
    forward=forward_report(forward_db,symbol) if forward_db else None
    return qualify_loaded(m,reports,digest,symbol,t,forward)


def qualify_loaded(m,reports,digest,symbol,thresholds,forward,now=None):
    """Assess already verified bundle and a single pinned forward report."""
    t=check_thresholds(thresholds)
    settings=m["settings"]
    g=Gates()
    g.check("strict recording audit",reports["audit"]["basic_quality_check"],"is",True)
    g.check("native pipeline completed",m["pipeline_completed"],"is",True)
    g.check("native evidence gates",m["evidence_gates_met"],"is",True)
    stages={"bundle":g.result()}
    stages["walk"],e=_walk(reports["walk_forward"],t["walk"],settings)
    stages["calibration"]=_calibration(e,t["calibration"])
    stages["regime"]=_regime(e,t["regime"])
    stages["ablation"]=_ablation(reports["ablation"],e)
    stages["offline_paper"]=_offline_paper(reports["paper"],settings,t["paper"])
    stages["forward_paper"]=_forward(forward,settings,t["paper"],reports["audit"]["last_observed"])
    offline=all(v["status"]=="pass" for k,v in stages.items() if k!="forward_paper")
    passed=offline and stages["forward_paper"]["status"]=="pass"
    return dict(schema_version=1,mode="performance_qualification",symbol=symbol,checked_at=time.time() if now is None else now,
                source_manifest_sha256=digest,source_snapshot=m["snapshot"],criteria=t,stages=stages,
                offline_criteria_passed=offline,forward_criteria_passed=stages["forward_paper"]["status"]=="pass",
                qualification_passed=passed,execution_enabled=False,live_probability=None,
                completeness_verified=False,live_trading_ready=False)


def read_report(path,symbol,manifest_sha=None):
    if not path:
        return dict(status="not_configured",execution_enabled=False)
    try:
        r=_json(_bytes(path,4*1024*1024))
        if (not _safe(r,symbol) or r["mode"]!="performance_qualification" or r["schema_version"]!=1
                or r["live_trading_ready"] is not False or r["completeness_verified"] is not False
                or (manifest_sha is not None and r["source_manifest_sha256"]!=manifest_sha)
                or set(r["stages"])!={"bundle","walk","calibration","regime","ablation","offline_paper","forward_paper"}):
            raise ValueError("invalid qualification report")
        for stage in r["stages"].values():
            if not isinstance(stage["gates"],list) or not stage["gates"]:
                raise ValueError("missing criteria")
            statuses=[]
            for row in stage["gates"]:
                op=row["operator"]
                if op not in ("is",">=","<="):
                    raise ValueError("unknown criterion operator")
                check=Gates()
                check.check(row["criterion"],row["actual"],op,row["threshold"])
                if row["status"]!=check.rows[0]["status"]:
                    raise ValueError("contradictory criterion result")
                statuses.append(row["status"])
            if set(statuses)-{"pass","fail","insufficient"}:
                raise ValueError("invalid criterion status")
            expected="pass" if all(s=="pass" for s in statuses) else "fail" if "fail" in statuses else "insufficient"
            if stage["status"]!=expected:
                raise ValueError("contradictory stage status")
        passed=all(s["status"]=="pass" for s in r["stages"].values())
        if (r["qualification_passed"] is not passed
                or r["offline_criteria_passed"] is not all(s["status"]=="pass" for k,s in r["stages"].items() if k!="forward_paper")
                or r["forward_criteria_passed"] is not (r["stages"]["forward_paper"]["status"]=="pass")):
            raise ValueError("contradictory qualification status")
        return dict(r,status="loaded")
    except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError,RecursionError):
        return dict(status="unavailable",execution_enabled=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bundle",required=True)
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--criteria",required=True,help="Explicit criteria JSON")
    p.add_argument("--forward-db",help="Separate later supervised paper journal")
    p.add_argument("--out",required=True,help="New qualification JSON file")
    a=p.parse_args()
    try:
        out=Path(a.out)
        if out.exists() or out.is_symlink():
            raise ValueError("qualification output must be a new file")
        # Refuse journal sidecars and paths inside the immutable input bundle.
        if Path(a.bundle).resolve() in out.resolve().parents or (a.forward_db and out.resolve() in
                {Path(str(Path(a.forward_db).resolve())+suffix) for suffix in ("","-wal","-shm","-journal")}):
            raise ValueError("choose a separate qualification output file")
        r=qualify(a.bundle,a.symbol,_json(_bytes(a.criteria,65536)),a.forward_db)
        write_json(out,r)
        print(json.dumps(r,indent=2,allow_nan=False))
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,sqlite3.Error,OSError) as exc:
        p.error(str(exc))
    raise SystemExit(0 if r["qualification_passed"] else 1)


if __name__=="__main__":
    main()
