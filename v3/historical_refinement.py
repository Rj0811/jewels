"""Bounded follow-up OHLCV hypothesis campaign; all selection uses seen data."""
import argparse
from collections import Counter,defaultdict
import hashlib
import json
import math
from pathlib import Path
from statistics import mean
from historical_backtest import collect,hash_object,write_exclusive,CODE_FILES
from historical_import import load_csv,digest_file,iso
from historical_execution import POLICIES,BASELINE
from historical_optimization import select as original_select,validate_frozen as original_validate
from historical_reporting import summarize
from historical_diagnostics import diagnostics
from historical_refinement_execution import simulate_refined

VERSION="ohlcv-refinement-v1"
# Prespecified one-factor hypotheses and one explicit combined hypothesis.
# No exhaustive grid or automatic parameter tuning.
def pool(**kwargs):return dict(POLICIES[BASELINE],**kwargs)
def fixed(**kwargs):return dict(POLICIES["structure_2r"],**kwargs)
def partial(**kwargs):return dict(POLICIES["structure_partial_trail"],**kwargs)
CATALOG={
    BASELINE:pool(),
    "structure_2r_control":fixed(),
    "partial_control":partial(),
    "pool_avoid_bpr":pool(exclude_zones=["BPR"]),
    "pool_avoid_bpr_ifvg":pool(exclude_zones=["BPR","IFVG"]),
    "pool_breaker_only":pool(include_zones=["breaker"]),
    "pool_avoid_choppy":pool(exclude_regimes=["choppy"]),
    "pool_avoid_compression":pool(exclude_volatility=["compression"]),
    "volume_110_2r":fixed(min_volume_ratio=1.1),
    "volume_125_2r":fixed(min_volume_ratio=1.25),
    "volume_150_2r":fixed(min_volume_ratio=1.5),
    "volume_125_no_bpr_ifvg":fixed(min_volume_ratio=1.25,exclude_zones=["BPR","IFVG"]),
    "pool_risk_cost_5":pool(min_risk_cost_ratio=5),
    "pool_risk_cost_10":pool(min_risk_cost_ratio=10),
    "structure_2r_wider_stop":fixed(stop_multiplier=1.5),
    "pool_deduplicate_setup":pool(deduplicate=True),
    "pool_cooldown_15m":pool(cooldown_minutes=15),
    "pool_adverse_entry_025r":pool(max_adverse_entry_r=.25),
    "partial_delayed_three_bar":partial(protection_activation_r=1.5,trail_bars=3),
    "partial_break_even_only":partial(break_even_only=True),
    "pool_horizon_2x":pool(horizon_multiple=2),
    "pool_horizon_3x":pool(horizon_multiple=3),
}
PLAN=dict(catalog=CATALOG,version=VERSION,explore_folds=3,forward_folds=2,max_censor_fraction=.10,
    min_positive_days=3,require_positive_normal_and_stress=True,require_improvement_every_fold=True,
    require_no_worse_stressed_drawdown_r=True,common_max_horizon_purge=True)

def normalized_revision():
    root=Path(__file__).resolve().parent
    files=(*CODE_FILES,"historical_refinement.py","historical_refinement_execution.py","historical_diagnostics.py")
    return hash_object({f:hashlib.sha256((root/f).read_bytes().replace(b"\r\n",b"\n")).hexdigest() for f in files})

def original_revisions():
    root=Path(__file__).resolve().parent
    source={f:(root/f).read_bytes().replace(b"\r\n",b"\n") for f in CODE_FILES}
    return {hash_object({f:hashlib.sha256(v.replace(b"\n",nl)).hexdigest() for f,v in source.items()}) for nl in (b"\n",b"\r\n")}

def read_json(path,max_bytes=128*1024*1024):
    p=Path(path)
    if p.is_symlink() or not p.is_file() or p.stat().st_size>max_bytes:raise ValueError("missing or oversized report")
    def reject(v):raise ValueError("nonfinite JSON: "+v)
    with p.open(encoding="utf-8") as f:return json.load(f,parse_constant=reject)

def prior_reports(directory):
    root=Path(directory)
    if (root/"holdout.json").exists() or (root/"holdout.json").is_symlink():
        raise ValueError("original holdout already exists; new unseen data required")
    dp=root/"development.json";vp=root/"validation.json"
    d,v=read_json(dp),read_json(vp)
    c=d["contract"];cfg=c["settings"]
    if (d["phase"]!="development" or v["phase"]!="validation" or c!=v["contract"] or c["instrument"]!="XAUUSD"
        or c["revision"] not in original_revisions() or c["policies"]!=POLICIES or c["baseline"]!=BASELINE
        or v["predecessor"]!={"development_sha256":digest_file(dp)}):
        raise ValueError("original reports do not match original campaign and source revision")
    for r in (d,v):
        if r["contract_sha256"]!=hash_object(c) or r["execution_enabled"] is not False or r["live_trading_ready"] is not False:
            raise ValueError("invalid original report contract")
        for p in r["policies"].values():
            if summarize(p["trades"])!=p["metrics"] or len(p["trades"])+sum(p["skips"].values())!=p["signals"]:
                raise ValueError("original trade statistics inconsistent")
    if set(d["policies"])!=set(POLICIES):raise ValueError("original development policy set incomplete")
    s=original_select(d["policies"],cfg)
    if set(v["policies"])!=set((BASELINE,s["selected"])):raise ValueError("original validation policy set changed")
    if s!=d["selection"] or s!=v["selection"] or original_validate(v["policies"],s,cfg)!=v["validation"] or v["validation"]["passes"]:
        raise ValueError("original campaign is not a verified failed validation")
    return d,v,dict(development_sha256=digest_file(dp),validation_sha256=digest_file(vp))

def blocks(c):
    d,v,h=(c["partitions"][k] for k in ("development","validation","holdout"))
    if not d[0]==c["source"]["first_open"]<d[1]==v[0]<v[1]==h[0]<h[1]==c["source"]["last_close"] or any(t%60 for t in (*d,*v,*h)):
        raise ValueError("invalid original chronology")
    def midpoint(a,b):return a+((b-a)//120)*60
    m=midpoint(*d);n=midpoint(*h)
    if not d[0]<m<d[1] or not h[0]<n<h[1]:raise ValueError("insufficient time blocks")
    return dict(explore=[[d[0],m],[m,d[1]],list(v)],validate=[[h[0],n],[n,h[1]]])

def filters(c,p):
    if p.get("include_zones") is not None and c["zone"] not in p["include_zones"]:return "zone_not_included"
    if c["zone"] in p.get("exclude_zones",[]):return "zone_excluded"
    if c["regime"] in p.get("exclude_regimes",[]):return "regime_excluded"
    if c["volatility"] in p.get("exclude_volatility",[]):return "volatility_excluded"
    return None

def setup_key(c):
    s=c.get("setup")
    if not s or s.get("formed_ts") is None:return None
    return c["side"],c["zone"],s["formed_ts"],s.get("zone_low"),s.get("zone_high")

def stressed_trade(row,base_cost,stress_cost):
    if row["status"]!="complete":return row
    net=row["net_points"]+base_cost-stress_cost;risk=row["risk_points"]
    return dict(row,net_points=net,net_r=net/(risk+stress_cost),
        initial_net_rr=(abs(row["target"]-row["entry"])-stress_cost)/(risk+stress_cost))

def metrics(trades):
    m=summarize(trades);running=peak=drawdown=0.;days=defaultdict(float)
    for r in trades:
        if r["status"]!="complete":continue
        running+=r["net_r"];peak=max(peak,running);drawdown=max(drawdown,peak-running)
        days[r["entry_ts"]//86400]+=r["net_r"]
    return dict(m,completed_max_drawdown_r=drawdown if m["complete"] else None,
        completed_days=len(days),positive_days=sum(v>0 for v in days.values()))

def evaluate(rows,signals,policy,cfg,end,*,details=False):
    horizon=cfg["horizon_minutes"]*policy.get("horizon_multiple",1)
    common=cfg["horizon_minutes"]*max(p.get("horizon_multiple",1) for p in CATALOG.values())
    trades=[];skips=Counter();seen=set();last_side={};blocked=0
    for index,c in signals:
        t=c["trigger_ts"]
        why="common_boundary_purge" if t+common*60>end else filters(c,policy)
        key=setup_key(c)
        if why is None and policy.get("deduplicate") and key is not None and key in seen:why="repeat_setup"
        if why is None and policy.get("cooldown_minutes") and t-last_side.get(c["side"],-10**20)<policy["cooldown_minutes"]*60:why="side_cooldown"
        if why is None and t<blocked:why="overlap"
        if why is not None:skips[why]+=1;continue
        r=simulate_refined(rows,index,c,policy,end=end,tick=cfg["tick"],cost=cfg["cost_points"],
            fixed_stop=cfg["fixed_stop_points"],horizon=horizon,selection_cost=cfg["cost_points"])
        if r["status"]=="skipped":skips[r["reason"]]+=1;continue
        trades.append(r);blocked=r["exit_ts"];last_side[c["side"]]=t
        if key is not None:seen.add(key)
    stress=[stressed_trade(r,cfg["cost_points"],cfg["stress_cost_points"]) for r in trades]
    result=dict(metrics=metrics(trades),stress_metrics=metrics(stress),signals=len(signals),skips=dict(skips))
    if details:
        groups={}
        for field in ("zone","regime","volatility","model","side"):
            by=defaultdict(list)
            for t in trades:by[t[field]].append(t)
            groups[field]={k:metrics(v) for k,v in by.items()}
        result.update(groups=groups,trades=trades)
    return result

def checks(row,base,cfg):
    a,b=row["metrics"],row["stress_metrics"]
    ba,bb=base["metrics"],base["stress_metrics"]
    enough=lambda m:m["total"]>0 and m["complete"]>=cfg["min_complete"] and m["censored"]/m["total"]<=PLAN["max_censor_fraction"]
    positive=lambda m:m["mean_net_r"] is not None and m["mean_net_r"]>0 and m["net_points"]>0
    return dict(sample=enough(a) and enough(b) and enough(ba) and enough(bb),
        normal_positive=positive(a),stress_positive=positive(b),
        normal_better=a["mean_net_r"] is not None and ba["mean_net_r"] is not None and a["mean_net_r"]>ba["mean_net_r"],
        stress_better=b["mean_net_r"] is not None and bb["mean_net_r"] is not None and b["mean_net_r"]>bb["mean_net_r"],
        drawdown=b["completed_max_drawdown_r"] is not None and bb["completed_max_drawdown_r"] is not None and b["completed_max_drawdown_r"]<=bb["completed_max_drawdown_r"],
        positive_days=b["positive_days"]>=PLAN["min_positive_days"])

def selection(folds,cfg):
    if len(folds)!=PLAN["explore_folds"]:raise ValueError("incomplete exploratory folds")
    comparisons={}
    for name in CATALOG:
        if name==BASELINE:continue
        gates=[checks(f["policies"][name],f["policies"][BASELINE],cfg) for f in folds]
        passing=all(all(g.values()) for g in gates)
        scores=[f["policies"][name]["stress_metrics"]["mean_net_r"] for f in folds]
        comparisons[name]=dict(fold_gates=gates,passes=passing,worst_fold_stress_r=min(scores) if all(x is not None for x in scores) else None)
    viable=[name for name,row in comparisons.items() if row["passes"]]
    best=min(viable,key=lambda n:(-comparisons[n]["worst_fold_stress_r"],n)) if viable else None
    return dict(selected=best,eligible=best is not None,comparisons=comparisons,reason="frozen_candidate" if best else "no_stable_positive_improvement")

def validation(folds,pick,cfg):
    gates=[checks(f["policies"][pick],f["policies"][BASELINE],cfg) for f in folds]
    passed=len(folds)==PLAN["forward_folds"] and all(all(g.values()) for g in gates)
    return dict(passes=passed,fold_gates=gates,reason="both_unseen_folds_passed" if passed else "frozen_hypothesis_rejected")

def validate_contract(c):
    cfg=c["settings"]
    if type(cfg["horizon_minutes"])!=int or not 1<=cfg["horizon_minutes"]<=480 or cfg["cost_points"]<=0 or cfg["stress_cost_points"]<=cfg["cost_points"] or cfg["min_complete"]<30:
        raise ValueError("refinement requires positive costs, higher stress cost, horizon <=480m and minimum 30 complete")
    result=blocks(c)
    common=cfg["horizon_minutes"]*3*60
    if any(b-a<=common for group in result.values() for a,b in group):raise ValueError("fold shorter than common purge horizon")
    return result

def validate_artifact(r,contract):
    if r["phase"]!="explore" or r["contract"]!=contract or r["contract_sha256"]!=hash_object(contract) or r["execution_enabled"] is not False:
        raise ValueError("exploratory artifact/contract mismatch")
    folds=r["folds"]
    if len(folds)!=len(contract["blocks"]["explore"]):raise ValueError("exploration fold count mismatch")
    for f,span in zip(folds,contract["blocks"]["explore"]):
        if f["period"]!=span or set(f["policies"])!=set(CATALOG):raise ValueError("invalid exploratory fold")
        for p in f["policies"].values():
            normal,stress=p["metrics"],p["stress_metrics"]
            cfg=contract["original_contract"]["settings"]
            if any(type(x)!=int or x<0 for x in p["skips"].values()) or normal["total"]+sum(p["skips"].values())!=p["signals"] or p["signals"]!=f["coverage"]["signals"]:
                raise ValueError("exploration counts inconsistent")
            for m in (normal,stress):
                if any(type(m[k])!=int or m[k]<0 for k in ("total","complete","censored","wins","losses","breakeven","positive_days","completed_days")) or m["total"]!=m["complete"]+m["censored"] or m["complete"]!=m["wins"]+m["losses"]+m["breakeven"] or not 0<=m["positive_days"]<=m["completed_days"]<=m["complete"]:
                    raise ValueError("exploration outcome counts inconsistent")
                for k in ("mean_net_r","net_points","completed_max_drawdown_r"):
                    if m["complete"]:
                        if type(m[k]) not in (int,float) or not math.isfinite(m[k]) or (k=="completed_max_drawdown_r" and m[k]<0):raise ValueError("invalid exploration metric")
                    elif m[k] is not None:raise ValueError("unexpected metric without complete outcomes")
            if any(normal[k]!=stress[k] for k in ("total","complete","censored","completed_days")) or (normal["complete"] and not math.isclose(stress["net_points"],normal["net_points"]-(cfg["stress_cost_points"]-cfg["cost_points"])*normal["complete"],rel_tol=1e-9,abs_tol=1e-8)):
                raise ValueError("stress path inconsistent")
    if r["selection"]!=selection(folds,contract["original_contract"]["settings"]):raise ValueError("frozen selection inconsistent")
    return r["selection"]

def run(a,notify=print):
    prior=Path(a.prior_dir).resolve();out=Path(a.out_dir).resolve()
    if out==prior or out.is_relative_to(prior):raise ValueError("use a separate new refinement directory")
    d,v,hashes=prior_reports(prior)
    out.mkdir(parents=True,exist_ok=True)
    dest=out/(a.phase+".json")
    if dest.exists() or dest.is_symlink():raise ValueError("phase report already exists")
    if a.phase=="diagnose":
        r=dict(diagnostics(d,v),predecessor=hashes,revision=normalized_revision())
        write_exclusive(dest,r);notify(f"Saved {dest.name}");return r
    c=d["contract"];cfg=c["settings"];windows=validate_contract(c)
    if not a.csv:raise ValueError("original 1-minute CSV required for replay")
    # Same bytes, convention and audit as original; no new provider/tick/split tuning.
    rows,source=load_csv(a.csv,60,c["source"]["stamp"])
    if source!=c["source"]:raise ValueError("CSV does not match original source hash and audit")
    contract=dict(mode=VERSION,revision=normalized_revision(),original_contract=c,predecessor=hashes,plan=PLAN,blocks=windows)
    explore_hash=None;pick=None
    if a.phase=="validate":
        if not a.confirm_unseen:raise ValueError("confirm the original holdout has not been inspected or tested")
        path=out/"explore.json";old=read_json(path)
        locked=validate_artifact(old,contract)
        if not locked["eligible"]:raise ValueError("original holdout remains sealed: no eligible refinement")
        pick=locked["selected"];explore_hash=digest_file(path)
    names=list(CATALOG) if a.phase=="explore" else [BASELINE,pick]
    folds=[]
    for i,(start,end) in enumerate(windows[a.phase],1):
        notify(f"{a.phase} fold {i}: {iso(start)} to {iso(end)}")
        signals,coverage=collect(rows,start,end,notify,cfg["tick"])
        results={}
        for name in names:
            notify(f"  evaluating {name}")
            results[name]=evaluate(rows,signals,CATALOG[name],cfg,end,details=a.phase=="validate")
        folds.append(dict(index=i,period=[start,end],coverage=coverage,policies=results))
    r=dict(mode=VERSION,phase=a.phase,contract=contract,contract_sha256=hash_object(contract),
        exploration_sha256=explore_hash,folds=folds,selection=selection(folds,cfg) if pick is None else locked,
        validation=None if pick is None else validation(folds,pick,cfg),execution_enabled=False,
        live_trading_ready=False,live_probability=None,completeness_verified=False,
        limitations=["Three seen-data stability folds are exploratory, not independent out-of-sample results.",
            "Original holdout is used once only for frozen two-fold prospective-style historical validation; no reselect.",
            "A failed refinement does not unlock original campaign and requires genuinely new unseen data for further qualification.",
            "OHLC-only reference simulation; no ML or runtime changes; XAUUSD does not prove XAUTUSD transfer."])
    write_exclusive(dest,r);notify(f"Saved {dest.name}; candidate={r['selection']['selected']}; validation={r['validation']}")
    return r

def parser():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--prior-dir",required=True,help="Original failed campaign directory")
    p.add_argument("--out-dir",required=True,help="New separate refinement output directory")
    p.add_argument("--csv",help="Original authoritative 1m file, identical bytes")
    p.add_argument("--phase",required=True,choices=("diagnose","explore","validate"))
    p.add_argument("--confirm-unseen",action="store_true",help="Explicitly attest original holdout has not been evaluated")
    return p

def main():
    p=parser();a=p.parse_args()
    try:run(a)
    except (OSError,ValueError,KeyError,TypeError,ArithmeticError) as exc:p.error(str(exc))

if __name__=="__main__":main()
