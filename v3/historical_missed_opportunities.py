"""Exhaustive OHLC rejection audit and causal, frozen missed-setup research.

Never opens the original holdout for simulation; does not modify live execution.
"""
import argparse
import hashlib
from bisect import bisect_left
from collections import Counter, defaultdict
import math
from pathlib import Path
from statistics import median

from historical_backtest import collect, hash_object, write_exclusive
from historical_execution import POLICIES, simulate
from historical_import import load_csv, digest_file, iso
from historical_refinement import (prior_reports, blocks, validate_contract, normalized_revision,
    metrics, stressed_trade, checks, read_json)
from historical_reporting import summarize
from historical_strategy import scan, MODELS, FRAMES
from historical_timeframes import Frames
from regime import classify

VERSION = "ohlcv-missed-v1"
CONTROL = "native_structure_2r"
CATALOG = {
    "range_sweep_reclaim": "Sweep prior 20-bar extreme and close back inside with directional body",
    "displaced_range_break": "Close beyond prior 20-bar extreme with body >= 1.5x median prior body",
    "trend_pullback_reclaim": "5m/15m aligned, three-bar pullback then close beyond prior bar extreme",
}
PLAN = dict(catalog=CATALOG, control=CONTROL, min_novel_complete=12,
    min_fresh_fold_days=7, seen_folds=3, fresh_folds=2, stop_buffer_ticks=1,
    reference="next open, structural stop, gross 2R, original costs/horizon, stop first",
    selection="all gates each fold, rank worst fold stressed R improvement, lexical tie break")

def replay(rows, index, candidate, policy, cfg, end):
    return simulate(rows, index, candidate, policy, end=end, tick=cfg["tick"],
        cost=cfg["cost_points"], fixed_stop=cfg["fixed_stop_points"],
        horizon=cfg["horizon_minutes"], selection_cost=cfg["cost_points"])

def stress(rows, cfg):
    return [stressed_trade(r, cfg["cost_points"], cfg["stress_cost_points"]) for r in rows]

def compact(r, cfg):
    result = {k:r.get(k) for k in ("status", "reason", "entry", "exit_ts", "initial_stop", "target", "net_points", "net_r")}
    result["stress_net_points"] = stressed_trade(r, cfg["cost_points"], cfg["stress_cost_points"])["net_points"] if r["status"] == "complete" else None
    return result

def independent_summary(results, cfg):
    evaluated = [r for r in results if r["status"] != "skipped"]
    complete = [r for r in evaluated if r["status"] == "complete"]
    stressed = stress(complete, cfg)
    return dict(attempts=len(results), unscorable=len(results)-len(evaluated),
        unscorable_reasons=dict(Counter(r["reason"] for r in results if r["status"]=="skipped")),
        complete=len(complete), censored=len(evaluated)-len(complete),
        positive=sum(r["net_points"]>0 for r in complete),
        negative=sum(r["net_points"]<0 for r in complete),
        breakeven=sum(r["net_points"]==0 for r in complete),
        positive_after_stress=sum(r["net_points"]>0 for r in stressed),
        mean_net_points=sum(r["net_points"] for r in complete)/len(complete) if complete else None,
        mean_stress_points=sum(r["net_points"] for r in stressed)/len(stressed) if stressed else None)

def audit_policy(rows, signals, name, cfg, end, expected=None):
    """Replicate original admission schedule; score every rejection independently."""
    admitted=[]; blocked=0; groups=defaultdict(lambda: [[], []]); ledger=[]
    policy=POLICIES[name]
    for index,c in signals:
        strict=replay(rows,index,c,policy,cfg,end)
        reason="overlap" if c["trigger_ts"]<blocked else strict["reason"] if strict["status"]=="skipped" else None
        if reason is None:
            admitted.append(strict);blocked=strict["exit_ts"];continue
        reference=replay(rows,index,c,POLICIES["structure_2r"],cfg,end)
        groups[reason][0].append(strict);groups[reason][1].append(reference)
        ledger.append(dict(trigger_ts=c["trigger_ts"],model=c["model"],side=c["side"],
            rejected_by=reason,strict_policy=compact(strict,cfg),standardized_2r=compact(reference,cfg)))
    skips={k:len(v[0]) for k,v in groups.items()}
    normal=summarize(admitted)
    if expected is not None and (expected["signals"]!=len(signals) or expected["skips"]!=skips
            or expected["metrics"]!=normal or expected["trades"]!=admitted):
        raise ValueError("original admission/results mismatch: "+name)
    return dict(signals=len(signals), admitted=len(admitted), rejected=len(ledger),
        original_reconciled=expected is not None, skips=skips, original_metrics=normal,
        by_reason={k:dict(strict_policy=independent_summary(v[0],cfg),
            standardized_2r=independent_summary(v[1],cfg)) for k,v in groups.items()}, ledger=ledger)

def alternatives(frames, native, native_reason, tick, names=tuple(CATALOG)):
    """All decisions use only closed candles at the trigger. No future labels."""
    one=list(frames.series[60])
    if len(one)<21:return [],0
    b=one[-1]; prior=one[-21:-1]; now=b.ts+60
    high=max(x.high for x in prior);low=min(x.low for x in prior)
    body=median(abs(x.close-x.open) for x in prior)
    found=[]; biases=None
    def bias():
        nonlocal biases
        if biases is None:biases={FRAMES[i]:frames.result(i,now)["bias"] for i in FRAMES}
        return biases
    if "range_sweep_reclaim" in names:
        if b.low<low<b.close and b.close>b.open and b.close<high:found.append(("range_sweep_reclaim","BUY",b.low))
        if b.high>high>b.close and b.close<b.open and b.close>low:found.append(("range_sweep_reclaim","SELL",b.high))
    if "displaced_range_break" in names and body>0:
        if b.close>high and b.close-b.open>=1.5*body:found.append(("displaced_range_break","BUY",b.low))
        if b.close<low and b.open-b.close>=1.5*body:found.append(("displaced_range_break","SELL",b.high))
    if "trend_pullback_reclaim" in names:
        p=one[-4]; q=one[-3]; r=one[-2]
        if p.close>q.close>r.close and b.close>r.high and b.close>b.open and all(bias()[k]=="bullish" for k in ("5m","15m")):
            found.append(("trend_pullback_reclaim","BUY",min(x.low for x in one[-4:])))
        if p.close<q.close<r.close and b.close<r.low and b.close<b.open and all(bias()[k]=="bearish" for k in ("5m","15m")):
            found.append(("trend_pullback_reclaim","SELL",max(x.high for x in one[-4:])))
    sides={c["side"] for c in native};out=[];suppressed=0
    for name,side,extreme in found:
        if side in sides:suppressed+=1;continue
        stop=(math.floor(extreme/tick+1e-8)-1)*tick if side=="BUY" else (math.ceil(extreme/tick-1e-8)+1)*tick
        if stop<=0 or not (stop<b.close if side=="BUY" else stop>b.close):continue
        context=classify(one,now);v=median(x.volume for x in prior)
        out.append(dict(version=VERSION,model=name,side=side,trigger_ts=now,reference_close=b.close,
            structural_stop=stop,structural_target=None,zone=name,biases=bias(),
            regime=context["regime"],volatility=context["volatility"],volume_ratio=b.volume/v if v else None,
            setup=dict(native_scan_reason=native_reason,opposite_native=bool(sides),prior_high=high,prior_low=low),
            orderflow=None,executable=False))
    return out,suppressed

def collect_discovery(rows,start,end,cfg,names,notify):
    times=[b.ts for b in rows];lo=bisect_left(times,start);hi=bisect_left(times,end)
    frames=Frames();native=[];novel=defaultdict(list);reasons=Counter();suppressed=0
    for i in range(max(0,lo-6100),hi):
        frames.advance(rows[i])
        if i<lo:continue
        current,why=scan(frames,cfg["tick"])
        for c in sorted(current,key=lambda x:(MODELS.index(x["model"]),x["side"])):
            if c["trigger_ts"]!=rows[i].ts+60:raise ValueError("noncausal native scan")
            native.append((i,c))
        extra,n=alternatives(frames,current,why,cfg["tick"],names);suppressed+=n
        for c in extra:
            novel[c["model"]].append((i,c));reasons[why]+=1
        if (i-lo+1)%10000==0:notify(f"Scanned {i-lo+1}/{hi-lo} minutes")
    return native,novel,dict(minutes=hi-lo,native=len(native),novel={k:len(novel[k]) for k in names},
        same_side_suppressed=suppressed,native_scan_reasons_for_novel=dict(reasons))

def schedule(rows,native,novel,cfg,end):
    """One position, common structural-2R reference. Native first on ties."""
    stream=sorted([(i,0,n,c) for n,(i,c) in enumerate(native)]+
        [(i,1,n,c) for n,(i,c) in enumerate(novel)],key=lambda x:x[:3])
    taken=[];extra=[];ledger=[];blocked=0;skips=Counter();novel_skips=Counter()
    for i,kind,_,c in stream:
        if kind or c["trigger_ts"]>=blocked:
            r=replay(rows,i,c,POLICIES["structure_2r"],cfg,end)
        else:r=None
        why="overlap" if c["trigger_ts"]<blocked else r["reason"] if r["status"]=="skipped" else None
        if kind:
            ledger.append(dict(trigger_ts=c["trigger_ts"],model=c["model"],side=c["side"],
                native_scan_reason=(c.get("setup") or {}).get("native_scan_reason"),
                opposite_native=(c.get("setup") or {}).get("opposite_native"),
                disposition=why or "admitted",reference=compact(r,cfg)))
        if why is None:
            taken.append(r);blocked=r["exit_ts"]
            if kind:extra.append(r)
        else:
            skips[why]+=1
            if kind:novel_skips[why]+=1
    return dict(signals=len(stream),skips=dict(skips),metrics=metrics(taken),stress_metrics=metrics(stress(taken,cfg)),
        novel_signals=len(novel),novel_skips=dict(novel_skips),novel_metrics=metrics(extra),
        novel_stress_metrics=metrics(stress(extra,cfg)),novel_ledger=ledger)

def gates(row,base,cfg):
    result=checks(row,base,cfg)
    a,b=row["novel_metrics"],row["novel_stress_metrics"]
    result.update(novel_sample=a["complete"]>=PLAN["min_novel_complete"] and a["total"]>0 and a["censored"]/a["total"]<=.1,
        novel_normal_positive=a["mean_net_r"] is not None and a["mean_net_r"]>0 and a["net_points"]>0,
        novel_stress_positive=b["mean_net_r"] is not None and b["mean_net_r"]>0 and b["net_points"]>0)
    return result

def choose(folds,cfg):
    if len(folds)!=PLAN["seen_folds"]:raise ValueError("incomplete seen folds")
    comparisons={}
    for name in CATALOG:
        test=[gates(f["policies"][name],f["policies"][CONTROL],cfg) for f in folds]
        scores=[(f["policies"][name]["stress_metrics"]["mean_net_r"],f["policies"][CONTROL]["stress_metrics"]["mean_net_r"]) for f in folds]
        comparisons[name]=dict(gates=test,passes=all(all(g.values()) for g in test),
            worst_stress_improvement=min(a-b for a,b in scores) if all(a is not None and b is not None for a,b in scores) else None)
    eligible=[k for k,v in comparisons.items() if v["passes"]]
    pick=min(eligible,key=lambda k:(-comparisons[k]["worst_stress_improvement"],k)) if eligible else None
    return dict(selected=pick,eligible=pick is not None,comparisons=comparisons)

def revision():
    return hash_object(dict(previous=normalized_revision(),new=hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n",b"\n")).hexdigest()))

def fresh_windows(source,original):
    if source["first_open"]<original["last_close"]:raise ValueError("fresh data overlaps original campaign, including sealed holdout")
    start,end=source["first_open"],source["last_close"]
    mid=start+((end-start)//120)*60
    spans=[[start,mid],[mid,end]]
    if any(b-a<PLAN["min_fresh_fold_days"]*86400 for a,b in spans):raise ValueError("fresh data requires at least seven calendar days per fold")
    return spans

def frozen_selection(old,contract,cfg):
    if old["phase"]!="explore" or old["contract"]!=contract or old["contract_sha256"]!=hash_object(contract) or old["execution_enabled"] is not False:
        raise ValueError("exploration contract mismatch")
    folds=old["folds"]
    if [f["period"] for f in folds]!=contract["seen_blocks"]:raise ValueError("seen folds mismatch")
    for f in folds:
        if set(f["policies"])!=set(CATALOG)|{CONTROL}:raise ValueError("incomplete frozen catalog")
        for name,p in f["policies"].items():
            for prefix,signal_key,skip_key in (("","signals","skips"),("novel_","novel_signals","novel_skips")):
                a,b=p[prefix+"metrics"],p[prefix+"stress_metrics"]
                if a["total"]+sum(p[skip_key].values())!=p[signal_key] or a["complete"]+a["censored"]!=a["total"]:
                    raise ValueError("frozen counts inconsistent")
                if any(a[k]!=b[k] for k in ("total","complete","censored")):raise ValueError("frozen stress path mismatch")
                if a["complete"] and not math.isclose(b["net_points"],a["net_points"]-(cfg["stress_cost_points"]-cfg["cost_points"])*a["complete"],abs_tol=1e-7):
                    raise ValueError("frozen stress cost mismatch")
            if len(p["novel_ledger"])!=p["novel_signals"] or sum(x["disposition"]=="admitted" for x in p["novel_ledger"])!=p["novel_metrics"]["total"]:
                raise ValueError("frozen novel ledger mismatch")
            if p["novel_signals"]!=(0 if name==CONTROL else f["coverage"]["novel"][name]) or p["signals"]!=f["coverage"]["native"]+p["novel_signals"]:
                raise ValueError("frozen coverage mismatch")
    result=choose(folds,cfg)
    if result!=old["selection"]:raise ValueError("frozen selection mismatch")
    if not result["eligible"]:raise ValueError("no eligible hypothesis for fresh validation")
    return result

def run(a,notify=print):
    prior=Path(a.prior_dir).resolve();out=Path(a.out_dir).resolve()
    if out==prior or out.is_relative_to(prior):raise ValueError("use a separate missed research directory")
    d,v,hashes=prior_reports(prior)
    c=d["contract"];cfg=c["settings"];seen=validate_contract(c)["explore"]
    contract=dict(version=VERSION,revision=revision(),original_contract=c,predecessor=hashes,plan=PLAN,seen_blocks=seen)
    out.mkdir(parents=True,exist_ok=True);dest=out/(a.phase+".json")
    if dest.exists() or dest.is_symlink():raise ValueError("phase report already exists")
    if a.phase=="validate":
        if not a.confirm_unseen or not a.fresh_csv or a.csv:raise ValueError("validation requires --fresh-csv and --confirm-unseen, not original CSV")
        path=out/"explore.json";locked=frozen_selection(read_json(path),contract,cfg);pick=locked["selected"]
        rows,source=load_csv(a.fresh_csv,60,c["source"]["stamp"])
        windows=fresh_windows(source,c["source"]);names=[pick]
        predecessor=digest_file(path)
    else:
        if not a.csv or a.fresh_csv:raise ValueError("original --csv required")
        rows,source=load_csv(a.csv,60,c["source"]["stamp"])
        if source!=c["source"]:raise ValueError("original CSV hash/audit mismatch")
        # Physically remove sealed bars from the replay input.
        rows=rows[:bisect_left([b.ts for b in rows],c["partitions"]["holdout"][0])]
        windows=seen;names=list(CATALOG);locked=None;predecessor=None
    result=dict(phase=a.phase,contract=contract,contract_sha256=hash_object(contract),source=source,
        exploration_sha256=predecessor,execution_enabled=False,live_trading_ready=False,live_probability=None,
        completeness_verified=False,limitations=[
        "Independent rejected-signal outcomes overlap and are not additive profits or proof of missed executable trades.",
        "Standardized gross 2R is a changed exit hypothesis, not the rejected policy or guaranteed net 2R.",
        "Novel means no native same-side candidate at that close, not proof an ideal trade was missed.",
        "Seen folds are exploratory; original holdout is excluded and cannot validate new hypotheses.",
        "Freshness/provider equivalence requires user attestation; OHLC cannot verify order flow or execution on XAUTUSD."])
    if a.phase=="audit":
        reports={}
        for phase,old in (("development",d),("validation",v)):
            start,end=c["partitions"][phase];notify(f"Auditing {phase}: {iso(start)} to {iso(end)}")
            signals,coverage=collect(rows,start,end,notify,cfg["tick"])
            if coverage!=old["coverage"]:raise ValueError("original scan coverage mismatch")
            policies={}
            for name,expected in old["policies"].items():
                notify("Replaying every rejection: "+name)
                policies[name]=audit_policy(rows,signals,name,cfg,end,expected)
            reports[phase]=dict(period=[start,end],coverage=coverage,policies=policies)
        result["partitions"]=reports
    else:
        folds=[]
        for start,end in windows:
            notify(f"{a.phase}: {iso(start)} to {iso(end)}")
            native,novel,coverage=collect_discovery(rows,start,end,cfg,names,notify)
            policies={CONTROL:schedule(rows,native,[],cfg,end)}
            for name in names:policies[name]=schedule(rows,native,novel[name],cfg,end)
            folds.append(dict(period=[start,end],coverage=coverage,policies=policies))
        result["folds"]=folds
        result["selection"]=choose(folds,cfg) if locked is None else locked
        if locked is not None:
            test=[gates(f["policies"][pick],f["policies"][CONTROL],cfg) for f in folds]
            result["validation"]=dict(passes=len(test)==2 and all(all(g.values()) for g in test),gates=test)
    write_exclusive(dest,result);notify(f"Saved {dest}");return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--prior-dir",required=True);p.add_argument("--out-dir",required=True)
    p.add_argument("--phase",required=True,choices=("audit","explore","validate"))
    p.add_argument("--csv");p.add_argument("--fresh-csv")
    p.add_argument("--confirm-unseen",action="store_true",help="Attest fresh CSV was never researched and uses original provider, instrument, volume and timestamps")
    try:run(p.parse_args())
    except (ValueError,KeyError,TypeError,OSError,ArithmeticError) as e:p.error(str(e))

if __name__=="__main__":main()
