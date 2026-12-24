"""Prespecified offline execution stress scenarios and observed-day block bootstrap."""
import argparse
from datetime import date
from decimal import Decimal
import json
import math
from pathlib import Path
import random
import sqlite3
import tempfile
import sys

import paper_replay
from performance import closed_metrics,observed_day_metrics
from research_runner import snapshot,write_json

DEFAULTS=dict(extra_cost_points=0,extra_slippage_points=0,spread_ticks_per_side=0,
              depth_fraction=1,entry_latency_add_seconds=0,exit_latency_add_seconds=0)


def numeric(x):
    return isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x)


def parse_plan(plan):
    if not isinstance(plan,dict) or set(plan)!={"scenarios","bootstrap"}:
        raise ValueError("explicit scenarios and bootstrap settings required")
    rows=plan["scenarios"]
    if not isinstance(rows,list) or not 1<=len(rows)<=16:
        raise ValueError("provide 1..16 stress scenarios")
    names={"baseline"}
    result=[]
    for row in rows:
        if not isinstance(row,dict) or set(row)-({"name"}|DEFAULTS.keys()):
            raise ValueError("unknown scenario field")
        name=row.get("name")
        if not isinstance(name,str) or not name.strip() or len(name)>80 or name in names:
            raise ValueError("scenario names must be unique, nonempty, and not baseline")
        names.add(name)
        s=dict(DEFAULTS,**row)
        for k in DEFAULTS:
            v=s[k]
            if not numeric(v) or v<0:
                raise ValueError("invalid scenario value: "+k)
        if type(s["spread_ticks_per_side"])!=int or not 0<s["depth_fraction"]<=1:
            raise ValueError("spread ticks must be an integer and depth fraction in (0,1]")
        if all(s[k]==v for k,v in DEFAULTS.items()):
            raise ValueError("scenario has no adverse perturbation")
        result.append(s)
    b=plan["bootstrap"]
    if (not isinstance(b,dict) or set(b)!={"block_days","min_days","min_blocks","replicates","seed"}
            or any(type(v)!=int for v in b.values()) or not 2<=b["block_days"]<=365
            or not b["block_days"]<=b["min_days"]<=10000 or not 2<=b["min_blocks"]<=10000
            or not 100<=b["replicates"]<=10000 or not 0<=b["seed"]<2**32):
        raise ValueError("invalid bootstrap settings")
    return result,dict(b)


def adverse_book(book,tick,scenario):
    """Synthetic execution-only haircut: no extra depth or improved price levels."""
    shift=Decimal(str(tick))*scenario["spread_ticks_per_side"]
    fraction=Decimal(str(scenario["depth_fraction"]))
    out={}
    for side,sign in (("buy",-1),("sell",1)):
        rows=[]
        seen=set()
        for level in book[side]:
            p=Decimal(str(level["price"]))+sign*shift
            q=Decimal(str(level["size"]))*fraction
            pf,qf=float(p),float(q)
            if (not math.isfinite(pf) or pf<=0 or pf in seen or not math.isfinite(qf)
                    or qf<0 or (q>0 and qf==0)):
                raise ValueError("stress transformation exceeds valid price/size range")
            seen.add(pf)
            rows.append(dict(price=pf,size=qf))
        out[side]=rows
    return out


def scenario_config(config,entry_latency,scenario):
    c=dict(config)
    extra=scenario["extra_cost_points"]+scenario["extra_slippage_points"]
    c["cost_per_unit"]=c["cost_per_unit"]+extra*c["point_value"]
    # Dynamic fees recompute actual costs on exit; add the friction to their
    # round-trip per-point surcharge too, not just the static risk floor.
    if c.get("linear_fee_rate") is not None:
        c["slippage_points"]=c.get("slippage_points",0)+extra
    c["exit_latency_seconds"]=c.get("exit_latency_seconds",.25)+scenario["exit_latency_add_seconds"]
    latency=entry_latency+scenario["entry_latency_add_seconds"]
    if not 0<=latency<5 or not 0<=c["exit_latency_seconds"]<5:
        raise ValueError("scenario latency exceeds simulator's supported freshness range")
    paper_replay.parse_config(c)
    return c,latency


def percentile(values,p):
    ordered=sorted(values)
    at=(len(ordered)-1)*p
    lo=int(at)
    hi=min(lo+1,len(ordered)-1)
    return ordered[lo]+(ordered[hi]-ordered[lo])*(at-lo)


def block_bootstrap(days,*,block_days,min_days,min_blocks,replicates,seed):
    """Resample contiguous observed UTC day blocks, not individual trades."""
    observed=[d for d in days if d["book_observations"]>0]
    dates=[date.fromisoformat(d["day"]).toordinal() for d in observed]
    pnl=[d["net_account_units"] for d in observed]
    n=len(pnl)
    if any(not numeric(v) for v in pnl) or dates!=sorted(set(dates)):
        raise ValueError("invalid ordered daily outcomes")
    starts=[i for i in range(n-block_days+1) if dates[i+block_days-1]-dates[i]==block_days-1]
    # Avoid silently excluding isolated observed days from the empirical sample.
    covered=set()
    for i in starts:
        covered.update(range(i,i+block_days))
    base=dict(observed_days=n,eligible_blocks=len(starts),covered_days=len(covered),
              block_days=block_days,replicates=replicates,seed=seed)
    if n<min_days or len(starts)<min_blocks or len(covered)!=n:
        return dict(base,status="insufficient",reason="too few contiguous day blocks or isolated observed days")
    if n*replicates>10_000_000:
        return dict(base,status="insufficient",reason="requested bootstrap exceeds bounded work budget")
    rng=random.Random(seed)
    totals=[]
    drawdowns=[]
    for _ in range(replicates):
        total=peak=dd=0.0
        remaining=n
        while remaining:
            i=rng.choice(starts)
            length=min(block_days,remaining)
            for v in pnl[i:i+length]:
                total+=v
                peak=max(peak,total)
                dd=max(dd,peak-total)
            remaining-=length
        totals.append(total)
        drawdowns.append(dd)
    return dict(base,status="evaluated",net_total_p05=percentile(totals,.05),
                net_total_p50=percentile(totals,.5),net_total_p95=percentile(totals,.95),
                daily_close_drawdown_p50=percentile(drawdowns,.5),
                daily_close_drawdown_p95=percentile(drawdowns,.95),
                nonpositive_resample_fraction=sum(v<=0 for v in totals)/replicates,
                interpretation="empirical resamples; not forecast probabilities or intraday drawdown")


def _summarize(report,bootstrap):
    if report.get("eligible") is not True:
        return dict(status="blocked",reason=report.get("reason","recording ineligible"))
    v=report["validation"]
    p=v["performance"]
    metrics=closed_metrics(v["closed_positions"])
    metrics.update(observed_day_metrics(p["daily_observations"],p["objective_points"]))
    complete=v["validation_complete"] is True and v["open_position"] is None and v["halt"] is None
    enough=v["sample_minimum_met"] is True and metrics["closed_trades"]>0
    b=block_bootstrap(p["daily_observations"],**bootstrap) if complete and enough else dict(
        status="insufficient",reason="unresolved or insufficient completed-position evidence")
    return dict(status="evaluated" if complete and enough else "insufficient" if complete else "incomplete",
                validation_complete=complete,sample_minimum_met=enough,metrics=metrics,counts=v["counts"],
                risk_denials=v["risk_denials"],halt=v["halt"],open_position=v["open_position"],
                daily_observations=p["daily_observations"],bootstrap=b)


def _delta(a,b):
    if a["status"]!="evaluated" or b["status"]!="evaluated":
        return None
    keys=("closed_trades","net_points","net_account_units","mean_net_points",
          "profit_factor_account_units","closed_equity_drawdown_account_units","target_rate",
          "positive_day_fraction","objective_day_fraction")
    return {k:a["metrics"][k]-b["metrics"][k] if numeric(a["metrics"][k]) and numeric(b["metrics"][k]) else None for k in keys}


def run(path,symbol,tick,config,plan,*,start,end,target,stop,cadence=5,entry_latency=.25,
        max_book_gap=5,min_closed=100,work_dir=None,progress=None):
    scenarios,bootstrap=parse_plan(plan)
    # Validate baseline assumptions before any snapshot or stress replay.
    cfg=paper_replay.parse_config(config)
    if (not all(numeric(v) for v in (tick,start,end,target,stop,cadence,entry_latency,max_book_gap))
            or not 0<start<end or min(tick,target,stop,cadence,max_book_gap)<=0
            or not 0<=entry_latency<5 or max_book_gap>10 or type(min_closed)!=int or min_closed<1
            or not isinstance(symbol,str) or not symbol.strip()):
        raise ValueError("invalid baseline replay settings")
    cost=cfg["cost_per_unit"]/cfg["point_value"]
    if (target-cost)/(stop+cost)<2:
        raise ValueError("baseline target, stop and cost violate simulator ratio constraint")
    notify=progress or (lambda msg:None)
    common=dict(start=start,end=end,target=target,stop=stop,cadence=cadence,
                max_book_gap=max_book_gap,min_closed=min_closed)
    result=dict(schema_version=1,mode="offline_stress_test",symbol=symbol,
                settings=dict(common,tick=tick,entry_latency=entry_latency,paper_config=config),
                bootstrap_settings=bootstrap,scenarios=[],execution_enabled=False,live_probability=None,
                completeness_verified=False,live_trading_ready=False)
    with tempfile.TemporaryDirectory(prefix=".stress-snapshot-",dir=work_dir) as tmp:
        frozen=Path(tmp)/"recording.sqlite"
        notify("Pinning recording snapshot")
        result["snapshot"]=snapshot(path,frozen,symbol)
        for s in [dict(DEFAULTS,name="baseline"),*scenarios]:
            name=s["name"]
            notify("Running "+name)
            entry=dict(name=name,perturbations={k:s[k] for k in DEFAULTS})
            try:
                c,latency=scenario_config(config,entry_latency,s)
                stressed_cost=c["cost_per_unit"]/c["point_value"]
                if (target-stressed_cost)/(stop+stressed_cost)<2:
                    raise ValueError("stressed cost violates simulator minimum net reward/risk ratio")
            except (ValueError,TypeError,OverflowError) as exc:
                if name=="baseline":
                    raise
                entry.update(status="infeasible",reason=str(exc))
            else:
                transform=None if s["spread_ticks_per_side"]==0 and s["depth_fraction"]==1 else lambda book:adverse_book(book,tick,s)
                try:
                    report=paper_replay.run(frozen,symbol,tick,c,**common,entry_latency=latency,execution_book=transform)
                    if name=="baseline":
                        result["audit"]=report["audit"]
                    elif result.get("audit")!=report["audit"]:
                        raise ValueError("scenario read a different audit")
                    summary=_summarize(report,bootstrap)
                    json.dumps(summary,allow_nan=False)
                    entry.update(summary)
                except (ValueError,TypeError,KeyError,ArithmeticError,sqlite3.Error) as exc:
                    entry.update(status="error",reason=str(exc))
            if name!="baseline":
                entry["delta_vs_baseline"]=_delta(entry,result["scenarios"][0])
            result["scenarios"].append(entry)
    result["all_scenarios_evaluated"]=all(s["status"]=="evaluated" for s in result["scenarios"])
    result["all_bootstraps_evaluated"]=all(s.get("bootstrap",{}).get("status")=="evaluated" for s in result["scenarios"])
    return result


def read_report(path,symbol):
    if not path:
        return dict(status="not_configured",execution_enabled=False)
    try:
        with Path(path).open("rb") as f:
            raw=f.read(8*1024*1024+1)
        if len(raw)>8*1024*1024:
            raise ValueError("oversized report")
        r=json.loads(raw)
        json.dumps(r,allow_nan=False)
        if (r["schema_version"]!=1 or r["mode"]!="offline_stress_test" or r["symbol"]!=symbol
                or r["execution_enabled"] is not False or r["live_probability"] is not None
                or r["completeness_verified"] is not False or r["live_trading_ready"] is not False):
            raise ValueError("incompatible report")
        s=r["scenarios"]
        if (not 2<=len(s)<=17 or s[0]["name"]!="baseline" or len({v["name"] for v in s})!=len(s)
                or any(v["status"] not in ("evaluated","insufficient","blocked","incomplete","infeasible","error") for v in s)
                or r["all_scenarios_evaluated"] is not all(v["status"]=="evaluated" for v in s)
                or r["all_bootstraps_evaluated"] is not all(v.get("bootstrap",{}).get("status")=="evaluated" for v in s)):
            raise ValueError("inconsistent stress report")
        return dict(r,status="loaded")
    except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError,RecursionError):
        return dict(status="unavailable",execution_enabled=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True)
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--config",required=True)
    p.add_argument("--plan",required=True)
    p.add_argument("--out",required=True)
    for name in ("tick","start","end","target","stop"):
        p.add_argument("--"+name,type=float,required=True)
    for name,default in (("cadence",5),("entry-latency",.25),("max-book-gap",5)):
        p.add_argument("--"+name,type=float,default=default)
    p.add_argument("--min-closed",type=int,default=100)
    args=vars(p.parse_args())
    try:
        path=args.pop("db")
        out=Path(args.pop("out"))
        if out.exists() or out.is_symlink() or out.resolve() in {Path(str(Path(path).resolve())+s) for s in ("","-wal","-shm","-journal")}:
            raise ValueError("choose a new separate output file")
        with open(args.pop("config"),encoding="utf-8") as f:
            config=json.load(f)
        with open(args.pop("plan"),encoding="utf-8") as f:
            plan=json.load(f)
        r=run(path,config=config,plan=plan,work_dir=out.parent,progress=lambda x:print(x,file=sys.stderr,flush=True),**args)
        write_json(out,r)
        print(json.dumps(r,indent=2,allow_nan=False))
    except (OSError,ValueError,KeyError,TypeError,ArithmeticError,sqlite3.Error) as exc:
        p.error(str(exc))
    raise SystemExit(2 if any(s["status"]=="error" for s in r["scenarios"]) else 0 if r["all_scenarios_evaluated"] and r["all_bootstraps_evaluated"] else 1)


if __name__=="__main__":
    main()
