"""Walk-forward exit-policy selection, only on development evidence; offline only."""
import argparse
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from position_comparison import parse_plan
from position_management import ExitPolicy, numeric
from performance import closed_metrics
import paper_replay
from research_runner import snapshot

BASELINE="fixed_baseline"

def settings(plan):
    keys={"policies","train_seconds","test_seconds","embargo_seconds","min_train_closed","min_test_closed",
          "min_improvement_points","near_best_points","max_train_drawdown_account_units"}
    if not isinstance(plan,dict) or set(plan)!=keys:
        raise ValueError("explicit fold, sample, sensitivity and selection settings required")
    policies=parse_plan({"policies":plan["policies"]})
    for key in ("train_seconds","test_seconds","min_train_closed","min_test_closed"):
        if type(plan[key])!=int or plan[key]<1:
            raise ValueError("invalid "+key)
    if type(plan["embargo_seconds"])!=int or plan["embargo_seconds"]<0:
        raise ValueError("invalid embargo")
    for key in ("min_improvement_points","near_best_points","max_train_drawdown_account_units"):
        if not numeric(plan[key]) or plan[key]<0:
            raise ValueError("invalid "+key)
    result=[(BASELINE,ExitPolicy()),*policies]
    if len({p for _,p in result})!=len(result) or len({p.fingerprint(1) for _,p in result})!=len(result):
        raise ValueError("duplicate exit policy settings")
    return result

def fold_plan(start,end,plan):
    train,test,embargo=(plan[k] for k in ("train_seconds","test_seconds","embargo_seconds"))
    count=math.floor((end-start-train-embargo)/test)
    if not 1<=count<=24:
        raise ValueError("require 1..24 complete planned holdouts")
    return [dict(index=i+1,development_start=start+i*test,development_end=start+i*test+train,
                 holdout_start=start+i*test+train+embargo,holdout_end=start+i*test+train+embargo+test) for i in range(count)]

def coverage(path,symbol,start,end,gap):
    """Declared sampled coverage; not exchange sequence completeness."""
    uri=Path(path).resolve().as_uri()+"?mode=ro"
    count=0;first=last=last_exchange=None;max_gap=0.;stale=0;resets=0;unordered=0
    with closing(sqlite3.connect(uri,uri=True)) as db:
        for kind,ts,obs in db.execute("SELECT kind,exchange_ts,observed_ts FROM events WHERE symbol=? "
                "AND observed_ts>=? AND observed_ts<? AND kind IN ('book','feed_reset') ORDER BY seq",(symbol,start,end)):
            if kind=="feed_reset":
                if obs>start:
                    resets+=1
                continue
            count+=1
            if not 0<=obs-ts<=5:
                stale+=1
            if last is not None:
                if obs<last or ts<=last_exchange:
                    unordered+=1
                max_gap=max(max_gap,obs-last,ts-last_exchange)
            else:
                first=obs
            last,last_exchange=obs,ts
    ok=bool(count and first-start<=gap and end-last<=gap and max_gap<=gap and not (stale or resets or unordered))
    return dict(adequate=ok,books=count,first=first,last=last,max_gap_seconds=max_gap,stale=stale,interior_resets=resets,unordered=unordered)

def evaluate(path,symbol,tick,config,policy,start,end,min_closed,common,quality):
    if not quality["adequate"]:
        return dict(status="incomplete",reason="sampled book coverage or continuity failed",metrics=None)
    r=paper_replay.run(path,symbol,tick,config,start=start,end=end,min_closed=min_closed,exit_policy=policy,**common)
    if not r.get("eligible"):
        return dict(status="ineligible",reason=r.get("reason"),metrics=None)
    v=r["validation"]
    m=closed_metrics(v["closed_positions"])
    m["positive_positions"]=sum(p["net_points"]>0 for p in v["closed_positions"])
    m["mean_mfe_points"]=(sum(p["management"]["mfe_points"] for p in v["closed_positions"])/m["closed_trades"] if m["closed_trades"] else None)
    m["mean_mae_points"]=(sum(p["management"]["mae_points"] for p in v["closed_positions"])/m["closed_trades"] if m["closed_trades"] else None)
    state="incomplete" if not v["validation_complete"] or v["pending_unfilled"] else "evaluated" if v["sample_minimum_met"] else "insufficient"
    return dict(status=state,metrics=m,reason=(v["halt"] or {}).get("reason"),pending_unfilled=v["pending_unfilled"],
                unresolved_position=v["open_position"] is not None,policy_id=policy.fingerprint(tick))

def choose(rows,plan):
    """Rank by development mean net points; tie-break lexically, baseline wins ties."""
    base=rows[BASELINE]
    if base["status"]!="evaluated":
        return dict(selected=None,reason="development baseline unavailable",sensitivity=None)
    def feasible(row):
        return row["status"]=="evaluated" and row["metrics"]["closed_equity_drawdown_account_units"]<=plan["max_train_drawdown_account_units"]
    if not feasible(base):
        return dict(selected=None,reason="development baseline exceeded drawdown limit",sensitivity=None)
    scores={k:r["metrics"]["mean_net_points"] for k,r in rows.items() if feasible(r)}
    best=max(scores.values())
    sensitivity=dict(eligible_policy_count=len(scores),planned_policy_count=len(rows),score_range_points=best-min(scores.values()),
                     near_best_policies=sorted(k for k,v in scores.items() if best-v<=plan["near_best_points"]),
                     development_scores=scores)
    # Do not silently choose among a truncated/ineligible policy set.
    if any(r["status"]!="evaluated" for r in rows.values()):
        return dict(selected=BASELINE,reason="incomplete development comparison; fixed fallback",sensitivity=sensitivity)
    threshold=plan["min_improvement_points"]
    candidates=[k for k,v in scores.items() if k!=BASELINE and v>scores[BASELINE] and v-scores[BASELINE]>=threshold]
    selected=sorted(candidates,key=lambda k:(-scores[k],k))[0] if candidates else BASELINE
    return dict(selected=selected,reason="development-only score and drawdown" if candidates else "no qualifying development improvement",sensitivity=sensitivity)

def delta(selected,baseline):
    if selected is None or selected["status"]!="evaluated" or baseline["status"]!="evaluated":
        return None
    return {k:selected["metrics"][k]-baseline["metrics"][k] for k in ("mean_net_points","net_account_units","closed_trades","closed_equity_drawdown_account_units")}

def run(path,symbol,tick,config,plan,*,start,end,target,stop,cadence=5,entry_latency=.25,max_book_gap=5,work_dir=None,progress=None):
    policies=dict(settings(plan))
    cfg=paper_replay.parse_config(config)
    if (not isinstance(symbol,str) or not symbol.strip() or not all(numeric(v) for v in (tick,start,end,target,stop,cadence,entry_latency,max_book_gap))
        or not 0<start<end or min(tick,target,stop,cadence,max_book_gap)<=0 or not 0<=entry_latency<5 or max_book_gap>5):
        raise ValueError("invalid optimization settings")
    cost=cfg["cost_per_unit"]/cfg["point_value"]
    if (target-cost)/(stop+cost)<2:
        raise ValueError("initial net reward/risk below simulator threshold")
    folds=fold_plan(start,end,plan)
    common=dict(target=target,stop=stop,cadence=cadence,entry_latency=entry_latency,max_book_gap=max_book_gap)
    out=dict(schema_version=1,mode="offline_exit_walk_forward",symbol=symbol,settings=dict(common,start=start,end=end,tick=tick,plan=plan,paper_config=config),
             policy_ids={k:v.fingerprint(tick) for k,v in policies.items()},folds=[],execution_enabled=False,live_probability=None,live_trading_ready=False,
             completeness_verified=False)
    notify=progress or (lambda msg:None)
    with TemporaryDirectory(prefix=".exit-optimization-",dir=work_dir) as tmp:
        frozen=Path(tmp)/"recording.sqlite"
        out["snapshot"]=snapshot(path,frozen,symbol)
        for f in folds:
            notify(f'Fold {f["index"]}/{len(folds)}: development')
            a,b=f["development_start"],f["development_end"]
            dq=coverage(frozen,symbol,a,b,max_book_gap)
            dev={name:evaluate(frozen,symbol,tick,config,p,a,b,plan["min_train_closed"],common,dq) for name,p in policies.items()}
            decision=choose(dev,plan)
            selected=decision["selected"]
            # Choice is frozen before even reading holdout coverage or outcomes.
            notify(f'Fold {f["index"]}/{len(folds)}: frozen holdout evaluation')
            a,b=f["holdout_start"],f["holdout_end"]
            hq=coverage(frozen,symbol,a,b,max_book_gap)
            baseline=evaluate(frozen,symbol,tick,config,policies[BASELINE],a,b,plan["min_test_closed"],common,hq)
            holdout=None if selected is None else baseline if selected==BASELINE else evaluate(frozen,symbol,tick,config,policies[selected],a,b,plan["min_test_closed"],common,hq)
            d=delta(holdout,baseline)
            td=delta(dev.get(selected),dev[BASELINE])
            warning=bool(selected not in (None,BASELINE) and d is not None and td is not None and td["mean_net_points"]>0 and d["mean_net_points"]<=0)
            out["folds"].append(dict(f,development_coverage=dq,holdout_coverage=hq,development=dev,selection=decision,
                holdout_baseline=baseline,holdout_selected=holdout,holdout_delta=d,development_delta=td,overfit_warning=warning))
    pairs=[f for f in out["folds"] if f["holdout_delta"] is not None]
    all_evaluated=len(pairs)==len(folds)
    out["summary"]=dict(planned_folds=len(folds),paired_evaluated_folds=len(pairs),all_paired_evaluated=all_evaluated,
        fully_evaluated_development_folds=sum(all(r["status"]=="evaluated" for r in f["development"].values()) for f in out["folds"]),
        fallback_folds=sum(f["selection"]["reason"]=="incomplete development comparison; fixed fallback" for f in out["folds"]),
        managed_selections=sum(f["selection"]["selected"] not in (None,BASELINE) for f in out["folds"]),
        overfit_warning_folds=sum(f["overfit_warning"] for f in out["folds"]),
        mean_fold_holdout_delta_points=(sum(f["holdout_delta"]["mean_net_points"] for f in pairs)/len(pairs) if all_evaluated else None),
        positive_holdout_delta_folds=sum(f["holdout_delta"]["mean_net_points"]>0 for f in pairs),
        unused_tail_seconds=end-folds[-1]["holdout_end"])
    return out

def read_report(path,symbol):
    if not path:
        return dict(status="not_configured",execution_enabled=False)
    try:
        with Path(path).open("rb") as f:
            raw=f.read(8*1024*1024+1)
        if len(raw)>8*1024*1024:
            raise ValueError("report too large")
        r=json.loads(raw)
        json.dumps(r,allow_nan=False)
        if (r["mode"]!="offline_exit_walk_forward" or r["schema_version"]!=1 or r["symbol"]!=symbol
                or r["execution_enabled"] is not False or r["live_probability"] is not None or r["live_trading_ready"] is not False):
            raise ValueError("invalid optimization report")
        plan=r["settings"]["plan"]
        policies=dict(settings(plan))
        planned=fold_plan(r["settings"]["start"],r["settings"]["end"],plan)
        if len(planned)!=len(r["folds"]) or any(any(f[k]!=v for k,v in p.items()) for f,p in zip(r["folds"],planned)):
            raise ValueError("fold plan mismatch")
        for f in r["folds"]:
            if set(f["development"])!=set(policies) or choose(f["development"],plan)!=f["selection"] or delta(f["holdout_selected"],f["holdout_baseline"])!=f["holdout_delta"]:
                raise ValueError("inconsistent stored fold results")
        if r["summary"]["planned_folds"]!=len(planned) or r["summary"]["paired_evaluated_folds"]!=sum(f["holdout_delta"] is not None for f in r["folds"]):
            raise ValueError("summary count mismatch")
        return dict(status="ready",summary=r["summary"],folds=[{k:f[k] for k in ("index","holdout_start","holdout_end","selection","holdout_delta","overfit_warning")} for f in r["folds"]],execution_enabled=False)
    except (OSError,ValueError,KeyError,TypeError,OverflowError):
        return dict(status="unavailable",execution_enabled=False)

def main():
    import sys
    p=argparse.ArgumentParser(description=__doc__)
    for key in ("db","config","plan","out"):
        p.add_argument("--"+key,required=True)
    p.add_argument("--symbol",default="XAUTUSD")
    for key in ("tick","start","end","target","stop"):
        p.add_argument("--"+key,required=True,type=float)
    p.add_argument("--cadence",type=float,default=5)
    p.add_argument("--entry-latency",type=float,default=.25)
    p.add_argument("--max-book-gap",type=float,default=5)
    a=vars(p.parse_args())
    try:
        config=json.loads(Path(a.pop("config")).read_text())
        plan=json.loads(Path(a.pop("plan")).read_text())
        out=Path(a.pop("out"))
        if out.exists():
            raise ValueError("output already exists")
        report=run(a.pop("db"),config=config,plan=plan,progress=lambda m:print(m,file=sys.stderr),**a)
        raw=json.dumps(report,indent=2,allow_nan=False)
        with out.open("x",encoding="utf-8") as f:
            f.write(raw+"\n")
        print(json.dumps(report["summary"]))
        raise SystemExit(0 if report["summary"]["all_paired_evaluated"] else 1)
    except (OSError,ValueError,KeyError,TypeError,ArithmeticError,sqlite3.Error) as exc:
        p.error(str(exc))

if __name__=="__main__":
    main()
