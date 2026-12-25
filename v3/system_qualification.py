"""Frozen historical reference and prospective shadow evidence gates; no authority."""
import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import time
from collections import defaultdict

from production_status import finite, flag_contract, read_object
from research_runner import digest, write_json
from research_pipeline import ID, HASH, KINDS, MODE as PIPELINE_MODE, MAX_STATUS, MAX_REPORT, valid_entry, safe_dir, checked_report, source_identity
from signal_quality import MODELS
from quality_validation import COMPLETE, EVALUATED
import shadow_filter
import forward_shadow

MODE="system_research_qualification"
CRITERIA={"portfolio_scenario","required_models","min_historical_complete","min_forward_complete",
          "min_model_complete","min_recent_complete","min_evidence_folds","min_forward_seconds",
          "max_reference_age_seconds","max_censor_fraction","min_target_rate_lower",
          "min_mean_net_points","min_forward_delta_points","max_mean_drop_points","max_target_drop",
          "max_unresolved_increase","min_portfolio_return_fraction","max_portfolio_drawdown_fraction",
          "max_portfolio_risk_overruns","max_deterioration_folds"}


def validate_config(p):
    if not isinstance(p,dict) or set(p)!={"reference_run_id","reference_manifest_sha256","interval_seconds","criteria"}:
        raise ValueError("explicit frozen reference and qualification criteria required")
    if (not isinstance(p["reference_run_id"],str) or not ID.fullmatch(p["reference_run_id"])
            or not isinstance(p["reference_manifest_sha256"],str) or not HASH.fullmatch(p["reference_manifest_sha256"])
            or type(p["interval_seconds"])!=int or not 300<=p["interval_seconds"]<=86400):
        raise ValueError("invalid reference identity or schedule")
    c=p["criteria"]
    if not isinstance(c,dict) or set(c)!=CRITERIA:
        raise ValueError("explicit qualification criteria required")
    if not isinstance(c["portfolio_scenario"],str) or not 1<=len(c["portfolio_scenario"])<=40:
        raise ValueError("named portfolio scenario required")
    models=c["required_models"]
    if (not isinstance(models,list) or not models or any(not isinstance(x,str) or x not in MODELS for x in models)
            or models!=sorted(set(models))):
        raise ValueError("sorted unique required models required")
    for k in ("min_historical_complete","min_forward_complete","min_model_complete","min_recent_complete","min_evidence_folds",
              "min_forward_seconds","max_reference_age_seconds","max_portfolio_risk_overruns","max_deterioration_folds"):
        lo=0 if k.startswith("max_") and k!="max_reference_age_seconds" else 1
        if type(c[k])!=int or not lo<=c[k]<=365*86400:
            raise ValueError("invalid criterion "+k)
    for k in ("max_censor_fraction","min_target_rate_lower","max_target_drop","max_unresolved_increase","max_portfolio_drawdown_fraction"):
        if not finite(c[k]) or not 0<=c[k]<=1:
            raise ValueError("invalid fraction "+k)
    if c["max_censor_fraction"]>=1 or c["max_portfolio_drawdown_fraction"]>=1:
        raise ValueError("unbounded loss or unresolved gate")
    for k in ("min_mean_net_points","min_forward_delta_points","max_mean_drop_points","min_portfolio_return_fraction"):
        if not finite(c[k]) or c[k]<0:
            raise ValueError("invalid nonnegative criterion "+k)
    return p


class Gates:
    def __init__(self):
        self.rows=[]
    def add(self,name,actual,op,limit,*,sample=False):
        valid=type(actual)==bool if op=="is" else finite(actual)
        ok=valid and (actual is limit if op=="is" else actual>=limit if op==">=" else actual<=limit)
        status="pass" if ok else "insufficient" if not valid or sample else "fail"
        self.rows.append(dict(criterion=name,actual=actual,operator=op,threshold=limit,status=status))
        return ok
    def missing(self,name):
        self.add(name,None,"is",True)
    def result(self,metrics=None):
        states={r["status"] for r in self.rows}
        return dict(status="fail" if "fail" in states else "insufficient" if "insufficient" in states or not states else "pass",
                    gates=self.rows,metrics={} if metrics is None else metrics)


def compact(m):
    n=m["attempted"];closed=m["complete"];unresolved=m["censored"]+m.get("pending",0)
    return dict(attempted=n,complete=closed,unresolved=unresolved,
                unresolved_fraction=unresolved/n if n else None,
                target_rate_lower=m.get("targets",m.get("target"))/n if n else None,mean_net_points=m["mean_net_points"])


def historical_groups(raw):
    s,p=raw["settings"],raw["plan"]
    cache=shadow_filter.validate_evidence(raw,s)
    _,_,selected=shadow_filter.evaluate(raw["candidates"],s,p,lambda c:cache[c["seq"]],with_decisions=True)
    groups=defaultdict(list)
    for c in raw["candidates"]:
        if c["seq"] in selected and selected[c["seq"]] in EVALUATED:
            model=c["candidate"]["model"]
            groups[model if model in MODELS else "unknown"].append(cache[c["seq"]])
    out={}
    for model,labels in groups.items():
        closed=[x["net_points"] for x in labels if x["status"] in COMPLETE]
        out[model]=compact(dict(attempted=len(labels),complete=len(closed),censored=len(labels)-len(closed),
                                targets=sum(x["status"]=="target" for x in labels),
                                mean_net_points=math.fsum(closed)/len(closed) if closed else None))
    return out


def load_reference(c):
    """Only the explicitly pinned archive, never the moving latest pointer."""
    import quality_validation, shadow_walk_forward, strategy_allocation, portfolio_risk
    cfg=c["system_qualification"]
    root=safe_dir(Path(c["work_dir"])/"candidate-research")
    folder=safe_dir(root/cfg["reference_run_id"])
    path=folder/"manifest.json"
    if path.is_symlink() or not path.is_file() or path.stat().st_size>MAX_STATUS or digest(path)!=cfg["reference_manifest_sha256"]:
        raise ValueError("reference manifest hash mismatch")
    manifest=read_object(path,max_bytes=MAX_STATUS)
    flag_contract(manifest,PIPELINE_MODE,c["symbol"])
    entry=valid_entry(manifest["entry"])
    if entry["run_id"]!=cfg["reference_run_id"] or not HASH.fullmatch(entry["source_identity"]) or not HASH.fullmatch(entry["snapshot"]["checkpoint"]):
        raise ValueError("reference source provenance missing")
    readers=dict(zip(KINDS,[quality_validation.read_report,shadow_filter.read_report,shadow_walk_forward.read_report,
                          strategy_allocation.read_report,portfolio_risk.read_report]))
    reports={}
    for kind,reader in readers.items():
        p=checked_report(folder,kind,entry)
        report=reader(p,c["symbol"])
        if report.get("status")!="ready" or report.get("through_seq")!=entry["snapshot"]["through_seq"]:
            raise ValueError("reference study failed validation")
        settings=report["settings"]
        if (settings["start"],settings["end"])!=(entry["start"],entry["end"]):
            raise ValueError("reference window mismatch")
        if kind=="shadow-filter":
            raw=read_object(p,max_bytes=MAX_REPORT)
            groups=historical_groups(raw)
        checked_report(folder,kind,entry)
        reports[kind]=report
    common=reports["shadow-filter"]["settings"]
    if any(any(r["settings"][k]!=common[k] for k in ("horizon","max_gap","cost_points")) for r in reports.values()):
        raise ValueError("reference replay assumptions disagree")
    if digest(path)!=cfg["reference_manifest_sha256"]:
        raise ValueError("reference manifest changed")
    return entry,reports,groups


def evidence_gates(m,criteria,minimum):
    g=Gates()
    n=m.get("complete")
    enough=g.add("completed outcomes",n,">=",minimum,sample=True)
    if enough:
        g.add("unresolved fraction",m.get("unresolved_fraction"),"<=",criteria["max_censor_fraction"])
        g.add("target fraction (all attempts)",m.get("target_rate_lower"),">=",criteria["min_target_rate_lower"])
        g.add("mean net price points",m.get("mean_net_points"),">=",criteria["min_mean_net_points"])
    return g


def drift(ref,recent,criteria,minimum):
    """No adverse performance inference until both groups meet the sample floor."""
    g=Gates()
    ok=g.add("reference complete",ref.get("complete"),">=",minimum,sample=True)
    ok=g.add("monitoring complete",recent.get("complete"),">=",minimum,sample=True) and ok
    changes={}
    if ok:
        for k,limit,op in (("mean_net_points","max_mean_drop_points",">="),
                           ("target_rate_lower","max_target_drop",">="),
                           ("unresolved_fraction","max_unresolved_increase","<=")):
            a,b=ref.get(k),recent.get(k)
            d=b-a if finite(a) and finite(b) else None
            changes[k]=d
            g.add(k+" change",d,op,-criteria[limit] if op==">=" else criteria[limit])
    return g.result(dict(reference=ref,monitoring=recent,changes=changes))


def historical_stages(reports,criteria):
    s=reports["shadow-filter"]["evaluation"]
    h=compact(s["holdout_selected"])
    g=evidence_gates(h,criteria,criteria["min_historical_complete"])
    g.add("development selected nonbaseline threshold",s["selection"]["selected"]!=shadow_filter.BASELINE,"is",True)
    g.add("native holdout evidence",s["holdout_comparison"]["evidence_minimum_met"],"is",True,sample=True)
    if h["complete"]>=criteria["min_historical_complete"]:
        g.add("no holdout deterioration",not s["holdout_comparison"]["deterioration_warning"],"is",True)
    stages={"fixed_threshold":g.result(h)}
    q=reports["quality-validation"]["summary"]["holdout"]["overall"]
    g=Gates();g.add("quality holdout complete",q["complete"],">=",criteria["min_historical_complete"],sample=True)
    g.add("native quality evidence",q["evidence_minimum_met"],"is",True,sample=True)
    stages["quality"]=g.result(q)
    for kind,name,foldkey,warnkey in (("shadow-walk-forward","rolling_threshold","threshold_evidence_folds","threshold_deterioration_folds"),
                                       ("strategy-allocation","allocation","allocation_evidence_folds","deterioration_folds")):
        m=reports[kind]["evaluation"]["summary"]
        v=m["pooled_holdout"]["selected"]
        g=evidence_gates(compact(v),criteria,criteria["min_historical_complete"])
        if g.add("selected-policy evidence folds",m[foldkey],">=",criteria["min_evidence_folds"],sample=True):
            g.add("deterioration folds",m[warnkey],"<=",criteria["max_deterioration_folds"])
        stages[name]=g.result(dict(complete=v["complete"],evidence_folds=m[foldkey],deterioration_folds=m[warnkey]))
    g=Gates()
    portfolio=reports["portfolio-risk"]["evaluation"]["scenarios"].get(criteria["portfolio_scenario"])
    if portfolio is None:
        g.missing("named portfolio scenario")
        metrics={}
    else:
        metrics=portfolio["metrics"]
        g.add("portfolio complete",metrics["complete"],">=",criteria["min_historical_complete"],sample=True)
        g.add("resolved chain",metrics["outcome_chain_resolved"],"is",True)
        g.add("portfolio native evidence",metrics["evidence_minimum_met"],"is",True,sample=True)
        g.add("no portfolio halt",metrics["halt_reason"] is None,"is",True)
        if metrics["complete"]>=criteria["min_historical_complete"]:
            g.add("portfolio interval return",metrics["return_fraction"],">=",criteria["min_portfolio_return_fraction"])
            g.add("portfolio closed drawdown",metrics["max_closed_drawdown_fraction"],"<=",criteria["max_portfolio_drawdown_fraction"])
            g.add("portfolio risk overruns",metrics["risk_overruns"],"<=",criteria["max_portfolio_risk_overruns"])
    stages["portfolio"]=g.result(metrics)
    return stages,h


def evaluate(c,now=None):
    now=time.time() if now is None else now
    cfg=c.get("system_qualification")
    result=dict(schema_version=1,mode=MODE,symbol=c["symbol"],configuration_id=c["configuration_id"],
                checked_at=now,status="not_configured",stages={},reference=None,forward=None,
                paper_review_eligible=False,paper_trading_ready=False,execution_enabled=False,
                live_probability=None,live_trading_ready=False,completeness_verified=False)
    if cfg is None:
        return result
    validate_config(cfg);criteria=cfg["criteria"];stages=result["stages"]
    g=Gates()
    try:
        entry,reports,groups=load_reference(c)
        result["reference"]=dict(run_id=entry["run_id"],manifest_sha256=cfg["reference_manifest_sha256"],
                                 start=entry["start"],end=entry["end"],completed_at=entry["completed_at"],
                                 through_seq=entry["snapshot"]["through_seq"],
                                 threshold=reports["shadow-filter"]["evaluation"]["selection"]["threshold"])
        g.add("reference predates evaluation",entry["completed_at"]<=now,"is",True)
        g.add("reference age seconds",now-entry["completed_at"],"<=",criteria["max_reference_age_seconds"])
        g.add("recording identity matches",entry["source_identity"]==source_identity(c),"is",True)
        with closing(sqlite3.connect(Path(c["recording"]["db"]).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
            checkpoint=forward_shadow.fingerprint(db,c["symbol"],entry["snapshot"]["through_seq"])
        g.add("source checkpoint matches",checkpoint==entry["snapshot"]["checkpoint"],"is",True)
        hist,h=historical_stages(reports,criteria)
        stages.update(hist)
        stages["reference"]=g.result()
    except (OSError,ValueError,TypeError,KeyError,AttributeError,ArithmeticError,sqlite3.Error):
        g.missing("verified pinned reference and source")
        stages["reference"]=g.result()
        entry=None
    f=forward_shadow.read_report(Path(c["work_dir"])/"forward-shadow.json",c["symbol"],
                                 configuration_id=c["configuration_id"],now=now)
    g=Gates()
    if f.get("status") not in ("ready","stale"):
        g.missing("validated prospective shadow report")
        stages["forward_contract"]=g.result(dict(report_status=f.get("status")))
    else:
        result["forward"]=dict(campaign=f["settings"]["campaign"],started_at=f["started_at"],
                               checked_at=f["checked_at"],through_seq=f["through_seq"],threshold=f["settings"]["threshold"])
        g.add("forward report fresh",f["status"]=="ready","is",True)
        g.add("no forward backlog",not f["backlog"],"is",True)
        g.add("recent source book at forward check",f["source_book_recent"],"is",True)
        try:
            with closing(sqlite3.connect(Path(c["recording"]["db"]).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
                db.execute("BEGIN")
                book=db.execute("SELECT seq,observed_ts FROM events WHERE symbol=? AND kind='book' ORDER BY seq DESC LIMIT 1",(c["symbol"],)).fetchone()
                reset=db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE symbol=? AND kind='feed_reset'",(c["symbol"],)).fetchone()[0]
            fresh=book is not None and book[0]>reset and finite(book[1]) and 0<=now-book[1]<=f["settings"]["max_gap"]
            g.add("current recording book recent",fresh,"is",True)
        except (OSError,sqlite3.Error,TypeError,ValueError):
            g.missing("current recording book recent")
        g.add("reported shadow settings match configuration",f["settings"]==c.get("shadow"),"is",True)
        g.add("campaign identity matches",f["campaign_id"]==forward_shadow.campaign_identity(c) if c.get("shadow") else False,"is",True)
        g.add("prospective duration seconds",f["checked_at"]-f["started_at"],">=",criteria["min_forward_seconds"],sample=True)
        comparable=False
        if entry is not None:
            hs=reports["shadow-filter"]["settings"]
            selected=reports["shadow-filter"]["evaluation"]["selection"]
            causal=entry["end"]<=entry["completed_at"]<=f["started_at"] and entry["snapshot"]["through_seq"]<=f["start_seq"]
            same=selected["threshold"]==f["settings"]["threshold"] and all(hs[k]==f["settings"][k] for k in ("horizon","max_gap","cost_points"))
            g.add("historical reference frozen before campaign",causal,"is",True)
            g.add("same threshold, horizon, gap and cost",same,"is",True)
            comparable=causal and same and stages["reference"]["status"]=="pass"
        else:
            g.missing("comparable frozen reference")
        stages["forward_contract"]=g.result()
        forward=compact(f["cumulative"]["filtered"])
        base=compact(f["cumulative"]["baseline"])
        g=evidence_gates(forward,criteria,criteria["min_forward_complete"])
        base_ok=g.add("forward baseline complete",base["complete"],">=",criteria["min_forward_complete"],sample=True)
        if base_ok and forward["complete"]>=criteria["min_forward_complete"]:
            g.add("baseline unresolved fraction",base["unresolved_fraction"],"<=",criteria["max_censor_fraction"])
            g.add("forward mean delta versus baseline",forward["mean_net_points"]-base["mean_net_points"],
                  ">=",criteria["min_forward_delta_points"])
        stages["forward_performance"]=g.result(dict(filtered=forward,baseline=base))
        recent=compact(f["last_7_ist_days"]["filtered"]);previous=compact(f["previous_7_ist_days"]["filtered"])
        stages["recent_drift"]=drift(previous,recent,criteria,criteria["min_recent_complete"])
        if comparable:
            stages["historical_forward_drift"]=drift(h,forward,criteria,max(criteria["min_historical_complete"],criteria["min_forward_complete"]))
            for model in criteria["required_models"]:
                historical=groups.get(model,{})
                fg=f.get("model_groups",{}).get(model)
                prospective=compact(fg["filtered"]) if fg else {}
                stage=drift(historical,prospective,criteria,criteria["min_model_complete"])
                # Require absolute model evidence too, not merely absence of a large drop.
                abs_g=evidence_gates(prospective,criteria,criteria["min_model_complete"])
                stage["gates"].extend(abs_g.rows)
                states={r["status"] for r in stage["gates"]}
                stage["status"]="fail" if "fail" in states else "insufficient" if "insufficient" in states else "pass"
                stages["model_"+model]=stage
        else:
            g=Gates();g.missing("comparable historical and forward observations")
            stages["historical_forward_drift"]=g.result()
    required={"reference","fixed_threshold","quality","rolling_threshold","allocation","portfolio",
              "forward_contract","forward_performance","recent_drift","historical_forward_drift"}|{"model_"+m for m in criteria["required_models"]}
    for name in sorted(required-set(stages)):
        g=Gates();g.missing("required evidence stage");stages[name]=g.result()
    states={s["status"] for s in stages.values()}
    status="disqualified" if "fail" in states else "waiting_for_evidence" if "insufficient" in states else "manual_paper_review_eligible"
    return dict(result,status=status,paper_review_eligible=status=="manual_paper_review_eligible")


def run(c,now=None):
    if c.get("system_qualification"):
        root=Path(c["work_dir"])
        safe_dir(root)
        out=root/"system-qualification.json"
        if out.is_symlink():raise ValueError("qualification output is symlink")
        from journal import writer_lease
        with writer_lease(root/"system-qualification"):
            r=evaluate(c,now)
            write_json(out,r)
            return r
    return evaluate(c,now)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",required=True)
    p.add_argument("--expected-config-id")
    p.add_argument("--save",action="store_true")
    a=p.parse_args()
    try:
        from automation_config import load
        c=load(a.config)
        if a.expected_config_id and c["configuration_id"]!=a.expected_config_id:
            raise ValueError("configuration changed")
        r=run(c) if a.save else evaluate(c)
        print(json.dumps(r,allow_nan=False,indent=2))
    except (OSError,ValueError,TypeError,KeyError,ArithmeticError,sqlite3.Error) as exc:
        p.error(str(exc))


if __name__=="__main__":main()
