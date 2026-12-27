"""Cost-aware OHLC research. No live trading or original holdout replay."""
import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
import hashlib
import math
from pathlib import Path

from historical_backtest import hash_object, write_exclusive
from historical_import import load_csv, digest_file, iso
from historical_execution import POLICIES, simulate
from historical_refinement import (prior_reports, validate_contract, validate_artifact,
    normalized_revision, read_json, metrics, checks, stressed_trade, PLAN as REFINEMENT_PLAN)
from historical_missed_opportunities import (collect_discovery, fresh_windows, choose as missed_choose,
    revision as missed_revision, PLAN as MISSED_PLAN)

VERSION="ohlcv-cost-aware-v1"
TREND="trend_pullback_reclaim"
CATALOG={
    "native_control":dict(stream="native",control=None),
    "trend_control":dict(stream="trend",control=None),
    "native_cost_envelope":dict(stream="native",control="native_control"),
    "native_context":dict(stream="native",control="native_control",context=True),
    "native_session_context":dict(stream="native",control="native_control",context=True,exclude_session=True),
    "native_cost_protection":dict(stream="native",control="native_control",protect=True),
    "trend_cost_envelope":dict(stream="trend",control="trend_control"),
    "trend_htf_context":dict(stream="trend",control="trend_control",context=True),
    "trend_cost_protection":dict(stream="trend",control="trend_control",protect=True),
}
PLAN=dict(version=VERSION,catalog=CATALOG,min_risk_stress_cost=5,net_target_r=2,
    range_minutes=60,max_target_range_multiple=1,activation_close_r=1,
    excluded_utc_hours=[8,13],seen_folds=3,fresh_folds=2,
    minimum_complete=30,selection="all three seen folds pass; worst stressed R improvement; lexical tie",
    cost_scenarios="same admitted path, normal and higher round-trip cost; gates use higher cost",
    control="native or trend-only gross 2R, same one-position schedule and horizon")

def revision():
    return hash_object(dict(refinement=normalized_revision(),missed=missed_revision(),
        new=hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n",b"\n")).hexdigest()))

def verify_predecessors(a):
    d,v,hashes=prior_reports(a.prior_dir);c=d["contract"];cfg=c["settings"];seen=validate_contract(c)["explore"]
    ref=Path(a.refinement_dir)/"explore.json";mp=Path(a.missed_dir)/"explore.json";ap=Path(a.missed_dir)/"audit.json"
    r,m,u=map(read_json,(ref,mp,ap))
    for x,rev in ((r,normalized_revision()),(m,missed_revision()),(u,missed_revision())):
        ct=x["contract"]
        if (x["contract_sha256"]!=hash_object(ct) or ct["original_contract"]!=c or ct["predecessor"]!=hashes
            or ct["revision"]!=rev or x["execution_enabled"] is not False or x["live_trading_ready"] is not False):
            raise ValueError("previous research contract mismatch")
    if (r["contract"]["plan"]!=REFINEMENT_PLAN or validate_artifact(r,r["contract"])["eligible"]
        or r["contract"]["blocks"]["explore"]!=seen):
        raise ValueError("refinement is not the failed seen-data campaign")
    if (m["phase"]!="explore" or m["contract"]["plan"]!=MISSED_PLAN or m["contract"]["seen_blocks"]!=seen
        or [f["period"] for f in m["folds"]]!=seen or missed_choose(m["folds"],cfg)!=m["selection"] or m["selection"]["eligible"]):
        raise ValueError("missed discovery is not a verified failed seen-data campaign")
    if u["phase"]!="audit" or u["contract"]!=m["contract"] or u["source"]!=c["source"] or m["source"]!=c["source"]:
        raise ValueError("missed audit mismatch")
    for phase,old in (("development",d),("validation",v)):
        fold=u["partitions"][phase]
        if fold["period"]!=c["partitions"][phase] or fold["coverage"]!=old["coverage"] or set(fold["policies"])!=set(old["policies"]):
            raise ValueError("audit coverage mismatch")
        for name,p in fold["policies"].items():
            o=old["policies"][name]
            if (not p["original_reconciled"] or p["original_metrics"]!=o["metrics"] or p["skips"]!=o["skips"]
                or p["signals"]!=o["signals"] or p["admitted"]!=len(o["trades"])
                or p["rejected"]!=len(p["ledger"]) or Counter(t["rejected_by"] for t in p["ledger"])!=p["skips"]):
                raise ValueError("audit reconciliation mismatch")
    for folder in (a.refinement_dir,a.missed_dir):
        p=Path(folder)/"validate.json"
        if p.exists() or p.is_symlink():raise ValueError("prior validation exists; separate fresh research required")
    return d,v,dict(hashes,refinement_sha256=digest_file(ref),missed_exploration_sha256=digest_file(mp),missed_audit_sha256=digest_file(ap))

def closed_range(rows,index):
    n=PLAN["range_minutes"]
    if index+1<n:return None
    window=rows[index+1-n:index+1]
    if window[-1].ts-window[0].ts!=(n-1)*60:return None
    return max(b.high for b in window)-min(b.low for b in window)

def envelope(rows,i,c,cfg,end,policy):
    """Admission at the reference next open. No future high/low in filters."""
    trigger=c["trigger_ts"]; stress=cfg["stress_cost_points"];tick=cfg["tick"]
    if trigger!=rows[i].ts+60:raise ValueError("noncausal signal")
    if trigger+cfg["horizon_minutes"]*60>end:return None,"partition_boundary"
    if i+1>=len(rows) or rows[i+1].ts!=trigger:return None,"missing_next_open"
    sign=1 if c["side"]=="BUY" else -1; entry=rows[i+1].open;stop=c["structural_stop"]
    risk=sign*(entry-stop)
    if not math.isfinite(risk) or risk<=0 or stop<=0:return None,"invalid_next_open_risk"
    if risk<PLAN["min_risk_stress_cost"]*stress:return None,"risk_below_stressed_cost_floor"
    if policy.get("context"):
        direction="bullish" if sign==1 else "bearish"
        if any(c["biases"][k]!=direction for k in ("5m","15m","1h")):return None,"higher_context_mismatch"
        if c["regime"] in ("choppy","unknown") or c["volatility"] in ("compression","unknown"):return None,"unfavorable_regime"
    if policy.get("exclude_session") and 8<=trigger%86400//3600<13:return None,"excluded_utc_session"
    # Reward minus cost divided by risk plus cost must reach two at stress cost.
    raw=entry+sign*(2*risk+3*stress)
    target=(math.ceil(raw/tick+1e-9) if sign==1 else math.floor(raw/tick-1e-9))*tick
    if target<=0:return None,"invalid_target"
    distance=sign*(target-entry)
    span=closed_range(rows,i)
    if span is None:return None,"range_not_contiguous"
    if distance>span*PLAN["max_target_range_multiple"]:return None,"target_exceeds_recent_range"
    return dict(entry=entry,stop=stop,risk=risk,target=target,range_points=span,
        stressed_initial_rr=(distance-stress)/(risk+stress)),None

def simulate_envelope(rows,i,c,policy,cfg,end):
    plan,why=envelope(rows,i,c,cfg,end,policy)
    if why:return dict(status="skipped",reason=why)
    entry,stop,risk,target=(plan[k] for k in ("entry","stop","risk","target"))
    sign=1 if c["side"]=="BUY" else -1;cost=cfg["cost_points"];stress=cfg["stress_cost_points"]
    trigger=c["trigger_ts"];initial_stop=stop;mfe=mae=0.;ambiguous=0;armed=False
    def result(status,reason,exit_ts,price=None):
        net=sign*(price-entry)-cost if status=="complete" else None
        return dict(status=status,reason=reason,model=c["model"],side=c["side"],trigger_ts=trigger,entry_ts=trigger,
            exit_ts=exit_ts,entry=entry,initial_stop=initial_stop,target=target,risk_points=risk,
            initial_net_rr=(sign*(target-entry)-cost)/(risk+cost),net_points=net,
            net_r=net/(risk+cost) if net is not None else None,ambiguous_candles=ambiguous,mfe_points=mfe,mae_points=mae,
            zone=c["zone"],regime=c["regime"],volatility=c["volatility"],biases=c["biases"],
            reference_close=c["reference_close"],volume_ratio=c.get("volume_ratio"),protection_armed=armed,
            cost_envelope=plan,exit_price=price)
    for j in range(i+1,i+1+cfg["horizon_minutes"]):
        ts=trigger+(j-i-1)*60
        if j>=len(rows) or rows[j].ts!=ts:return result("censored","missing_candle_or_data_end",ts)
        b=rows[j];last=ts+60
        if sign*(b.open-stop)<=0:return result("complete","protected_stop" if armed else "stop",last,b.open)
        if sign*(b.open-target)>=0:return result("complete","target",last,target)
        favorable=b.high if sign==1 else b.low;adverse=b.low if sign==1 else b.high
        if sign*(adverse-stop)<=0:
            ambiguous+=int(sign*(favorable-target)>=0)
            return result("complete","protected_stop" if armed else "stop",last,stop)
        if sign*(favorable-target)>=0:return result("complete","target",last,target)
        mfe=max(mfe,sign*(favorable-entry));mae=max(mae,-sign*(adverse-entry))
        # A close-confirmed 1R move only changes protection for the next bar.
        if policy.get("protect") and not armed and sign*(b.close-entry)>=risk:
            raw=entry+sign*stress;tick=cfg["tick"]
            stop=(math.ceil(raw/tick+1e-9) if sign==1 else math.floor(raw/tick-1e-9))*tick
            armed=True
    return result("complete","timeout",last,rows[i+cfg["horizon_minutes"]].close)

def cost_diagnostics(trades,cfg):
    complete=[r for r in trades if r["status"]=="complete"]
    n=len(complete);gross=math.fsum(r["net_points"]+cfg["cost_points"] for r in complete)
    def group(key):
        by=defaultdict(list)
        for r in complete:by[key(r)].append(r)
        return {k:dict(complete=len(rs),net_points=math.fsum(r["net_points"] for r in rs),
            stress_points=math.fsum(r["net_points"]+cfg["cost_points"]-cfg["stress_cost_points"] for r in rs),
            mean_net_r=math.fsum(r["net_r"] for r in rs)/len(rs)) for k,rs in sorted(by.items())}
    return dict(complete=n,gross_points=gross if n else None,normal_cost_total=n*cfg["cost_points"],
        break_even_round_trip_cost=gross/n if n else None,
        losses_after_1r=sum(r["net_points"]<0 and r["mfe_points"]>=r["risk_points"] for r in complete),
        by_zone=group(lambda r:r["zone"]),by_regime=group(lambda r:r["regime"]),
        by_alignment=group(lambda r:str(sum(r["biases"][k]==("bullish" if r["side"]=="BUY" else "bearish") for k in ("5m","15m","1h")))),
        by_session=group(lambda r:("00-08" if r["entry_ts"]%86400<8*3600 else "08-13" if r["entry_ts"]%86400<13*3600 else "13-21" if r["entry_ts"]%86400<21*3600 else "21-24")))

def evaluate(rows,signals,name,cfg,end):
    p=CATALOG[name];trades=[];skips=Counter();blocked=0
    for i,c in signals:
        if c["trigger_ts"]<blocked:skips["overlap"]+=1;continue
        if p["control"] is None:
            r=simulate(rows,i,c,POLICIES["structure_2r"],end=end,tick=cfg["tick"],cost=cfg["cost_points"],
                fixed_stop=cfg["fixed_stop_points"],horizon=cfg["horizon_minutes"],selection_cost=cfg["cost_points"])
        else:r=simulate_envelope(rows,i,c,p,cfg,end)
        if r["status"]=="skipped":skips[r["reason"]]+=1;continue
        trades.append(r);blocked=r["exit_ts"]
    stressed=[stressed_trade(r,cfg["cost_points"],cfg["stress_cost_points"]) for r in trades]
    return dict(signals=len(signals),skips=dict(skips),metrics=metrics(trades),stress_metrics=metrics(stressed),
        diagnostics=cost_diagnostics(trades,cfg),trades=trades)

def select(folds,cfg):
    if len(folds)!=3:raise ValueError("three seen folds required")
    comparisons={}
    for name,p in CATALOG.items():
        control=p["control"]
        if control is None:continue
        gs=[];scores=[]
        for f in folds:
            a,b=f["policies"][name],f["policies"][control]
            gs.append(checks(a,b,cfg));x=a["stress_metrics"]["mean_net_r"];y=b["stress_metrics"]["mean_net_r"]
            scores.append(x-y if x is not None and y is not None else None)
        comparisons[name]=dict(control=control,fold_gates=gs,passes=all(all(g.values()) for g in gs),
            worst_stress_improvement=min(scores) if None not in scores else None)
    viable=[k for k,v in comparisons.items() if v["passes"]]
    pick=min(viable,key=lambda k:(-comparisons[k]["worst_stress_improvement"],k)) if viable else None
    return dict(selected=pick,eligible=pick is not None,comparisons=comparisons)

def verify_frozen(old,contract,cfg):
    if old["phase"]!="explore" or old["contract"]!=contract or old["contract_sha256"]!=hash_object(contract) or old["execution_enabled"] is not False:
        raise ValueError("frozen contract mismatch")
    folds=old["folds"]
    if [f["period"] for f in folds]!=contract["seen_blocks"]:raise ValueError("fold mismatch")
    for f in folds:
        if set(f["policies"])!=set(CATALOG):raise ValueError("catalog mismatch")
        for name,p in f["policies"].items():
            stream=CATALOG[name]["stream"];trades=p["trades"]
            expected=f["coverage"]["native"] if stream=="native" else f["coverage"]["novel"][TREND]
            if (p["signals"]!=expected or p["signals"]!=len(trades)+sum(p["skips"].values())
                or metrics(trades)!=p["metrics"] or metrics([stressed_trade(t,cfg["cost_points"],cfg["stress_cost_points"]) for t in trades])!=p["stress_metrics"]
                or cost_diagnostics(trades,cfg)!=p["diagnostics"]):
                raise ValueError("frozen result mismatch")
            if any(not f["period"][0]<=t["trigger_ts"]<t["exit_ts"]<=f["period"][1] for t in trades):
                raise ValueError("frozen trade boundary mismatch")
    choice=select(folds,cfg)
    if choice!=old["selection"] or not choice["eligible"]:raise ValueError("no verified qualifying hypothesis; fresh validation blocked")
    return choice

def run(a,notify=print):
    d,v,hashes=verify_predecessors(a);c=d["contract"];cfg=c["settings"];seen=validate_contract(c)["explore"]
    out=Path(a.out_dir).resolve()
    for directory in (a.prior_dir,a.refinement_dir,a.missed_dir):
        root=Path(directory).resolve()
        if out==root or out.is_relative_to(root):raise ValueError("use separate new output directory")
    contract=dict(version=VERSION,revision=revision(),original_contract=c,predecessor=hashes,plan=PLAN,seen_blocks=seen)
    out.mkdir(parents=True,exist_ok=True);dest=out/(a.phase+".json")
    if dest.exists() or dest.is_symlink():raise ValueError("phase report already exists")
    result=dict(phase=a.phase,contract=contract,contract_sha256=hash_object(contract),
        execution_enabled=False,live_trading_ready=False,live_probability=None,completeness_verified=False,
        limitations=["Seen folds are exploratory, not independent evidence; no original holdout replay.",
          "Fixed normal/stressed modeled costs and reference next-open fills, not verified spread or slippage.",
          "Range envelope is a backward-looking feasibility proxy, not a predicted target or confirmed pool.",
          "Protection starts after a completed 1R close, with stop-first ambiguity; opening gaps may lose money.",
          "No machine learning or runtime promotion; XAUUSD OHLC does not verify XAUTUSD order flow."])
    if a.phase=="diagnose":
        result["diagnostics"]={p["phase"]:cost_diagnostics(p["policies"]["structure_pool"]["trades"],cfg) for p in (d,v)}
    else:
        if a.phase=="validate":
            if not a.confirm_unseen or not a.fresh_csv or a.csv:raise ValueError("fresh CSV and unseen attestation required")
            path=out/"explore.json";choice=verify_frozen(read_json(path),contract,cfg)
            pick=choice["selected"];control=CATALOG[pick]["control"];names=[control,pick]
            rows,source=load_csv(a.fresh_csv,60,c["source"]["stamp"]);windows=fresh_windows(source,c["source"])
            result["exploration_sha256"]=digest_file(path)
        else:
            if not a.csv or a.fresh_csv:raise ValueError("identical original CSV required")
            rows,source=load_csv(a.csv,60,c["source"]["stamp"])
            if source!=c["source"]:raise ValueError("original CSV hash/audit mismatch")
            rows=rows[:bisect_left([b.ts for b in rows],c["partitions"]["holdout"][0])]
            names=list(CATALOG);windows=seen;choice=None
        folds=[]
        for start,end in windows:
            notify(f"{a.phase}: {iso(start)} to {iso(end)}")
            native,novel,coverage=collect_discovery(rows,start,end,cfg,[TREND],notify)
            streams={"native":native,"trend":novel[TREND]}
            policies={}
            for name in names:
                notify("Evaluating "+name);policies[name]=evaluate(rows,streams[CATALOG[name]["stream"]],name,cfg,end)
            folds.append(dict(period=[start,end],coverage=coverage,policies=policies))
        result.update(source=source,folds=folds,selection=select(folds,cfg) if choice is None else choice)
        if choice is not None:
            gates=[checks(f["policies"][pick],f["policies"][control],cfg) for f in folds]
            result["validation"]=dict(passes=len(gates)==2 and all(all(g.values()) for g in gates),gates=gates)
    write_exclusive(dest,result);notify(f"Saved {dest}");return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for flag in ("prior-dir","refinement-dir","missed-dir","out-dir"):p.add_argument("--"+flag,required=True)
    p.add_argument("--phase",required=True,choices=("diagnose","explore","validate"))
    p.add_argument("--csv");p.add_argument("--fresh-csv");p.add_argument("--confirm-unseen",action="store_true")
    try:run(p.parse_args())
    except (ValueError,KeyError,TypeError,OSError,ArithmeticError) as exc:p.error(str(exc))

if __name__=="__main__":main()
