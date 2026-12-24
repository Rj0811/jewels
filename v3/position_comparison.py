"""Compare predeclared exit policies on the same immutable market recording."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
import paper_replay
from performance import closed_metrics, observed_day_metrics
from position_management import ExitPolicy, parse_experiment, experiment_dict, numeric
from research_runner import snapshot

def parse_plan(plan):
    if not isinstance(plan,dict) or set(plan)!={"policies"} or not isinstance(plan["policies"],list) or not 1<=len(plan["policies"])<=8:
        raise ValueError("provide 1..8 prespecified exit policies")
    names={"fixed_baseline"}
    result=[]
    for row in plan["policies"]:
        if not isinstance(row,dict) or set(row)!={"name","policy"}:
            raise ValueError("invalid exit policy row")
        name=row["name"]
        if not isinstance(name,str) or not name.strip() or len(name)>80 or name in names:
            raise ValueError("duplicate or invalid exit policy name")
        policy=parse_experiment(row["policy"])
        if policy==ExitPolicy():
            raise ValueError("comparison policy has no active management")
        result.append((name,policy))
        names.add(name)
    return result

def summarize(report):
    out=dict(status="ineligible",reason=report.get("reason"),policy_id=report.get("exit_policy_id"))
    if report.get("eligible") is not True:
        return out
    v=report["validation"]
    exits=v["closed_positions"]
    metrics=closed_metrics(exits)
    metrics.update(observed_day_metrics(v["performance"]["daily_observations"],v["performance"]["objective_points"]))
    out.update(status="evaluated" if v["sample_minimum_met"] else "insufficient" if v["validation_complete"] else "incomplete",
               metrics=metrics,counts=v["counts"],halt=v["halt"],open_position=v["open_position"],
               pending_unfilled=v["pending_unfilled"],risk_denials=v["risk_denials"])
    def exc(key):
        vals=[p["management"][key] for p in exits]
        return mean(vals) if vals else None
    out["excursions"]=dict(mean_mfe_points=exc("mfe_points"),mean_mae_points=exc("mae_points"),
        closed_position_count=len(exits),basis="observed executable top-of-book through final fill; not continuous market extrema")
    out["outcomes"]=[dict(candidate_id=p["candidate_id"],entry=p["entry"],initial_stop=p["initial_stop"],
                         final_stop=p["stop"],net_points=p["net_points"],net=p["net"],reason=p["reason"],
                         exit_ts=p["exit_ts"],mfe_points=p["management"]["mfe_points"],mae_points=p["management"]["mae_points"],
                         scale_out_legs=sum(l.get("reason")=="scale_out" for l in p["exit_legs"]),
                         entry_regime=p["management"].get("entry_regime"),confirmed_swing=p["management"].get("confirmed_swing")) for p in exits]
    return out

def run(path,symbol,tick,config,plan,*,start,end,target,stop,cadence=5,entry_latency=.25,max_book_gap=5,min_closed=100,work_dir=None):
    policies=parse_plan(plan)
    # Validate settings before taking a potentially large snapshot.
    cfg=paper_replay.parse_config(config)
    if (not all(numeric(v) for v in (tick,start,end,target,stop,cadence,entry_latency,max_book_gap))
            or not 0<start<end or min(tick,target,stop,cadence,max_book_gap)<=0
            or not 0<=entry_latency<5 or max_book_gap>10 or type(min_closed)!=int or min_closed<1
            or not isinstance(symbol,str) or not symbol.strip()):
        raise ValueError("invalid comparison settings")
    cost=cfg["cost_per_unit"]/cfg["point_value"]
    if (target-cost)/(stop+cost)<2:
        raise ValueError("initial net reward/risk below simulator threshold")
    common=dict(start=start,end=end,target=target,stop=stop,cadence=cadence,entry_latency=entry_latency,max_book_gap=max_book_gap,min_closed=min_closed)
    out=dict(mode="offline_exit_policy_comparison",schema_version=1,symbol=symbol,
             settings=dict(common,tick=tick,paper_config=config),policies=[],execution_enabled=False,
             live_probability=None,live_trading_ready=False,completeness_verified=False)
    with TemporaryDirectory(prefix=".exit-comparison-",dir=work_dir) as tmp:
        frozen=Path(tmp)/"recording.sqlite"
        out["snapshot"]=snapshot(path,frozen,symbol)
        for name,policy in [("fixed_baseline",ExitPolicy()),*policies]:
            report=paper_replay.run(frozen,symbol,tick,config,**common,exit_policy=policy)
            if "audit" not in out:
                out["audit"]=report["audit"]
            elif out["audit"]!=report["audit"]:
                raise ValueError("policy audit differs from baseline")
            row=dict(name=name,policy=experiment_dict(policy),**summarize(report))
            base=out["policies"][0] if out["policies"] else None
            if base:
                row["delta_vs_baseline"]=None
                if row["status"]==base["status"]=="evaluated":
                    keys=("closed_trades","net_points","net_account_units","mean_net_points","closed_equity_drawdown_account_units","target_rate")
                    row["delta_vs_baseline"]={k:row["metrics"][k]-base["metrics"][k] for k in keys}
            out["policies"].append(row)
    out["all_policies_evaluated"]=all(row["status"]=="evaluated" for row in out["policies"])
    return out

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for key in ("db","config","plan","out"):
        p.add_argument("--"+key,required=True)
    p.add_argument("--symbol",default="XAUTUSD")
    for key in ("tick","start","end","target","stop"):
        p.add_argument("--"+key,required=True,type=float)
    p.add_argument("--cadence",type=float,default=5)
    p.add_argument("--entry-latency",type=float,default=.25)
    p.add_argument("--max-book-gap",type=float,default=5)
    p.add_argument("--min-closed",type=int,default=100)
    a=vars(p.parse_args())
    try:
        config=json.loads(Path(a.pop("config")).read_text())
        plan=json.loads(Path(a.pop("plan")).read_text())
        out=Path(a.pop("out"))
        if out.exists():
            raise ValueError("output already exists")
        report=run(a.pop("db"),config=config,plan=plan,**a)
        raw=json.dumps(report,indent=2,allow_nan=False)
        with out.open("x",encoding="utf-8") as f:
            f.write(raw+"\n")
        print(json.dumps({"output":str(out),"all_policies_evaluated":report["all_policies_evaluated"],"execution_enabled":False}))
        raise SystemExit(0 if report["all_policies_evaluated"] else 1)
    except (OSError,ValueError,KeyError,TypeError,ArithmeticError) as exc:
        p.error(str(exc))

if __name__=="__main__":
    main()
