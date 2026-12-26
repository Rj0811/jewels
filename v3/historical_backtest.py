"""Standalone OHLCV research runner. No runtime, journal, or paper integration."""
import argparse
from bisect import bisect_left
from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

from historical_import import load_csv,iso,utc_timestamp,digest_file
from historical_timeframes import Frames,compare_higher
from historical_strategy import scan,VERSION,MODELS
from historical_execution import POLICIES,BASELINE
from historical_optimization import evaluate,select,validate_frozen

SCHEMA=1
PHASES=("development","validation","holdout")
CODE_FILES=("historical_import.py","historical_timeframes.py","historical_strategy.py","historical_execution.py",
            "historical_reporting.py","historical_optimization.py","historical_backtest.py","structure.py","structure_discovery.py","regime.py","market_context.py")

def hash_object(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()

def revision():
    root=Path(__file__).resolve().parent
    return hash_object({f:digest_file(root/f) for f in CODE_FILES})

def partitions(first,last,validation_start=None,holdout_start=None):
    if (validation_start is None)!=(holdout_start is None):raise ValueError("provide both explicit split timestamps or neither")
    a=first+((last-first)//120)*60 if validation_start is None else validation_start
    b=first+((last-first)*3//240)*60 if holdout_start is None else holdout_start
    if not first<a<b<last or a%60 or b%60:raise ValueError("invalid chronological partitions")
    return dict(development=[first,a],validation=[a,b],holdout=[b,last])

def settings(a):
    p=dict(tick=a.tick,cost_points=a.cost_points,stress_cost_points=a.stress_cost_points,
           fixed_stop_points=a.fixed_stop_points,horizon_minutes=a.horizon_minutes,min_complete=a.min_complete)
    if not all(type(v) in (int,float) and math.isfinite(v) for v in p.values()) or p["tick"]<=0 or p["fixed_stop_points"]<=0 or not 0<=p["cost_points"]<=p["stress_cost_points"] or not 1<=p["horizon_minutes"]<=1440 or p["min_complete"]<1:
        raise ValueError("invalid simulation settings")
    return p

def write_exclusive(path,data):
    """Create an immutable-by-convention report, never overwrite prior results."""
    raw=json.dumps(data,indent=2,allow_nan=False)+"\n"
    with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=path.parent,prefix=".historical-",delete=False) as f:
        temp=Path(f.name)
        try:f.write(raw)
        except BaseException:
            f.close();temp.unlink(missing_ok=True);raise
    try:os.link(temp,path)
    finally:temp.unlink(missing_ok=True)

def check_report(path,phase,contract):
    if path.is_symlink() or not path.is_file():raise ValueError(f"{phase} report required")
    with path.open(encoding="utf-8") as f:r=json.load(f)
    if r["phase"]!=phase or r["contract"]!=contract or r["contract_sha256"]!=hash_object(contract) or r["execution_enabled"] is not False:
        raise ValueError("previous report does not match frozen contract")
    return r

def collect(rows,start,end,notify=lambda message:None,tick=.01):
    times=[b.ts for b in rows]
    lo=bisect_left(times,start);hi=bisect_left(times,end)
    frames=Frames();signals=[];reasons=Counter();models=Counter()
    # Same bounded causal warmup as the rolled frames. No earlier trades are
    # held across the phase boundary, and later candles never enter features.
    for i in range(max(0,lo-6100),hi):
        b=rows[i];frames.advance(b)
        if i<lo:continue
        candidates,reason=scan(frames,tick)
        reasons[reason]+=1
        for c in sorted(candidates,key=lambda x:(MODELS.index(x["model"]),x["side"])):
            if c["trigger_ts"]!=b.ts+60:raise ValueError("noncausal scan")
            signals.append((i,c));models[c["model"]]+=1
        if (i-lo+1)%10000==0:notify(f"Scanned {i-lo+1}/{hi-lo} minutes; {len(signals)} hypotheses")
    return signals,dict(minutes=hi-lo,reasons=dict(reasons),models=dict(models),signals=len(signals))

def run(a,notify=print):
    cfg=settings(a);source=Path(a.csv).resolve()
    output=Path(a.out_dir).resolve()
    if output==source or output==source.parent or output.is_relative_to(source):raise ValueError("use a separate output directory")
    rows,quality=load_csv(source,60,a.timestamp_convention)
    split=partitions(quality["first_open"],quality["last_close"],
                     utc_timestamp(a.validation_start) if a.validation_start else None,
                     utc_timestamp(a.holdout_start) if a.holdout_start else None)
    higher={}
    for interval,path in ((300,a.csv_5m),(900,a.csv_15m),(3600,a.csv_1h)):
        if path:
            bs,q=load_csv(path,interval,a.higher_timestamp_convention or a.timestamp_convention)
            higher[str(interval)]=dict(audit=q,comparison=compare_higher(rows,bs,interval))
    contract=dict(schema_version=SCHEMA,revision=revision(),strategy_version=VERSION,instrument="XAUUSD",
        provider=a.provider,volume_kind=a.volume_kind,source=quality,higher=higher,partitions=split,settings=cfg,
        policies=POLICIES,baseline=BASELINE,model_priority=list(MODELS),
        execution_model="next open; gap censor; stop first; no bid/ask or order flow")
    output.mkdir(parents=True,exist_ok=True)
    dest=output/(a.phase+".json")
    if dest.exists() or dest.is_symlink():raise ValueError("phase already exists; never overwrite a research report")
    selection=None;predecessor=None
    if a.phase!="development":
        dev_path=output/"development.json"
        dev=check_report(dev_path,"development",contract)
        selection=select(dev["policies"],cfg)
        if dev["selection"]!=selection:raise ValueError("development selection inconsistent")
        predecessor=dict(development_sha256=digest_file(dev_path))
        if a.phase=="holdout":
            val_path=output/"validation.json";val=check_report(val_path,"validation",contract)
            if val["predecessor"]!=predecessor or val["selection"]!=selection or val["validation"]!=validate_frozen(val["policies"],selection,cfg):
                raise ValueError("validation artifact inconsistent")
            if not val["validation"]["passes"]:raise ValueError("holdout remains sealed: validation gates failed")
            predecessor["validation_sha256"]=digest_file(val_path)
    start,end=split[a.phase]
    notify(f"{a.phase}: {iso(start)} to {iso(end)}; {len(rows)} total source candles")
    signals,coverage=collect(rows,start,end,notify,cfg["tick"])
    names=list(POLICIES) if a.phase=="development" else list(dict.fromkeys((BASELINE,selection["selected"])))
    results={}
    for name in names:
        notify(f"Evaluating {name}")
        normal=evaluate(rows,signals,name,cfg,end)
        stress=evaluate(rows,signals,name,cfg,end,stress=True)
        normal["stress_metrics"]=stress["metrics"];results[name]=normal
    per_model={}
    if a.phase=="development":
        selection=select(results,cfg)
        # Independent model streams, not additive portfolio performance.
        for model in MODELS:
            per_model[model]=evaluate(rows,signals,"structure_2r",cfg,end,model=model)
    validation=validate_frozen(results,selection,cfg) if a.phase!="development" else None
    report=dict(schema_version=SCHEMA,phase=a.phase,contract=contract,contract_sha256=hash_object(contract),
        predecessor=predecessor,coverage=coverage,policies=results,independent_model_research=per_model,
        selection=selection,validation=validation,execution_enabled=False,live_trading_ready=False,
        completeness_verified=False,live_probability=None,limitations=[
            "XAUUSD is not XAUTUSD. OHLCV proxies cannot verify order flow or executable fills.",
            "Time blocks are chronological calendar-time splits; no label crosses a partition.",
            "Opening prices and fixed round-trip costs are reference assumptions; spread/funding/slippage are not observed.",
            "Stop-first on ambiguous candles; incomplete paths censored; completed-only metrics are not portfolio or account returns.",
            "Volume is descriptive; higher files are audit-only, signals use complete derived UTC candles.",
            "Development selects only once; validation/holdout compare frozen baseline and selection, never promote runtime settings."])
    write_exclusive(dest,report)
    notify(f"Saved {dest.name}; selection={selection}; validation={validation}")
    return report

def parser():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--csv",required=True,help="Authoritative 1-minute XAUUSD CSV")
    for name in ("5m","15m","1h"):p.add_argument("--csv-"+name)
    p.add_argument("--timestamp-convention",required=True,choices=("open","close"))
    p.add_argument("--higher-timestamp-convention",choices=("open","close"))
    p.add_argument("--provider",required=True,help="Data provider or unknown")
    p.add_argument("--volume-kind",required=True,choices=("tick","trade","unknown"))
    p.add_argument("--tick",type=float,required=True,help="Historical instrument price increment, not Delta runtime tick")
    p.add_argument("--cost-points",type=float,required=True,help="Modeled total round-trip cost")
    p.add_argument("--stress-cost-points",type=float,required=True)
    p.add_argument("--fixed-stop-points",type=float,required=True)
    p.add_argument("--horizon-minutes",type=int,default=60)
    p.add_argument("--min-complete",type=int,default=30)
    p.add_argument("--validation-start");p.add_argument("--holdout-start")
    p.add_argument("--phase",choices=PHASES,required=True);p.add_argument("--out-dir",required=True)
    return p

def main():
    p=parser();a=p.parse_args()
    try:run(a)
    except (OSError,ValueError,KeyError,TypeError,ArithmeticError) as exc:p.error(str(exc))

if __name__=="__main__":main()
