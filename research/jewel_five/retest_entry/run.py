"""V2 pullback timing experiment, November only. No live execution."""
import argparse,json,sys
from pathlib import Path
from dataclasses import dataclass,asdict
from itertools import product
from collections import Counter
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from discover import features,FOLDS
from v2.run import make_signals,market_structure
from v3.run import Config as V3Config,replay as v3_replay,metrics,RULE
from v2_loss_review.run import context,execute,Config as ExitConfig
from exit_analysis.run import load_prices

HORIZON=60

@dataclass(frozen=True)
class Config:
    max_distance:float
    wait_bars:int
    stop:str
    allow_direct:bool=True

def key(z):return f"d{z.max_distance:g}_w{z.wait_bars}_{z.stop}_{'direct' if z.allow_direct else 'retest_only'}"

def find_plan(x,i,d,anchor,cfg,fold_end):
    """Freeze original sweep anchor at signal close. Wait causally for closed
    retest, next-open fill only if quote still lies between anchor and bound.
    Return plan or expiry reason and last observation bar, independent of P&L."""
    o,h,l,c=(x[k].to_numpy() for k in ("open","high","low","close"))
    t=x.index
    if not np.isfinite(anchor) or d*(c[i]-anchor)<=0:return None,"invalid_anchor",i
    for j in range(i,min(i+cfg.wait_bars+1,len(t)-1)):
        # A completed subsequent candle breaching the original sweep cancels.
        if j>i:
            if t[j]>=fold_end or t[j].weekday()>=5:return None,"boundary",j
            adverse=l[j] if d==1 else h[j]
            if d*(adverse-anchor)<=0:return None,"anchor_invalidated",j
            confirmed=(0<d*(c[j]-anchor)<=cfg.max_distance and
                       d*(adverse-anchor)<=cfg.max_distance and d*(c[j]-o[j])>0)
        else:
            confirmed=cfg.allow_direct and 0<d*(c[j]-anchor)<=cfg.max_distance
        if not confirmed:continue
        e=j+1;last=e+HORIZON-1
        if last>=len(t) or t[last]>=fold_end or t[e].weekday()>=5 or t[last].weekday()>=5:
            return None,"boundary",e
        entry=float(o[e]);dist=d*(entry-anchor)
        if dist<=0:return None,"anchor_invalidated_at_open",e
        if dist>cfg.max_distance:
            # Opening quote outside allowed zone: no fill, continue waiting.
            continue
        stop=entry-d*5
        if cfg.stop=="structural":
            atr=x.atr.iloc[j]
            if not np.isfinite(atr):return None,"structural_risk_rejected",e
            stop=anchor-d*max(.1,.1*atr)
            risk=d*(entry-stop)
            if not 1.5<=risk<=5:
                # no trade if structural stop would require widening beyond 5.
                continue
        return (e,last,d,entry,float(stop)),"direct" if j==i else "retest",e
    return None,"expired",min(i+cfg.wait_bars+1,len(t)-1)

def build_plans(x,sig,cf,fold,cfg):
    start,end=(pd.Timestamp(v,tz="UTC") for v in FOLDS[fold])
    t=x.index
    result=[]
    for i in np.flatnonzero(sig):
        if t[i]<start or t[i]>=end or t[i].weekday()>=5:continue
        # enforce baseline full-horizon constraint before arming.
        if i+HORIZON>=len(t) or t[i+HORIZON]>=end or t[i+HORIZON].weekday()>=5:continue
        p,reason,resolve=find_plan(x,int(i),int(sig[i]),float(cf.anchor.iloc[i]),cfg,end)
        result.append((int(i),p,reason,resolve))
    return result

def run_schedule(x,entries,cf,tape=None):
    """Only one pending setup or open position. New signals while busy are
    not independently traded. Signal at the close of exit/resolution bar is allowed."""
    trades=[];counts=Counter();busy_until=0;busy_kind=""
    for i,p,reason,resolve in entries:
        if i<busy_until:
            counts["blocked_"+busy_kind]+=1;continue
        counts[reason]+=1
        if p is None:
            busy_until=resolve;busy_kind="pending";continue
        q=execute(x,p,ExitConfig("fixed_target"),tape)
        q.update(signal_time=x.index[i].isoformat(),signal_index=i,anchor=float(cf.anchor.iloc[i]),
                 entry_distance=float(p[2]*(p[3]-cf.anchor.iloc[i])),entry_kind=reason,wait_minutes=p[0]-i-1)
        trades.append(q);busy_until=q["exit_index"];busy_kind="position"
    return pd.DataFrame(trades),dict(counts)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--data",type=Path,required=True);p.add_argument("--out",type=Path,required=True)
    p.add_argument("--tick-audit",action="store_true")
    a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    x=features(a.data)
    if len(x)!=43200 or str(x.index[0].date())!="2026-11-01" or str(x.index[-1].date())!="2026-11-30":raise ValueError("November only")
    sig=make_signals(x)[RULE];st=market_structure(x);cf=context(x,sig)
    config_list=[Config(d,w,s) for d,w,s in product((4.,5.),(5,10),("fixed5","structural"))]
    config_list += [Config(5.,10,s,False) for s in ("fixed5","structural")]
    candidates=[]
    for z in config_list:
        results={}
        for f in ("discovery","validation"):
            t,counts=run_schedule(x,build_plans(x,sig,cf,f,z),cf)
            results[f]=metrics(t);results[f+"_dispositions"]=counts
        candidates.append(dict(config=asdict(z),**results))
    enough=[z for z in candidates if min(z[k]["trades"] for k in ("discovery","validation"))>=20]
    eligible=[z for z in enough if min(z[k]["mean_net"] for k in ("discovery","validation"))>0]
    if not enough:raise RuntimeError("no adequate samples")
    winner=max(eligible or enough,key=lambda z:min(z[k]["mean_net"] for k in ("discovery","validation")))
    cfg=Config(**winner["config"]); print("locked",winner,"eligible",len(eligible),flush=True)
    (a.out/"development_candidates.json").write_text(json.dumps(candidates,indent=2))
    # Predeclared comparators: no waiting (distance filter), mandatory retest,
    # bounded structural retest. Do not reselect after final period.
    variants={key(z):z for z in (cfg,Config(5.,0,"fixed5"),Config(5.,10,"fixed5",False),
                Config(5.,10,"structural",False))}
    comparison={};baseline={}
    for f in FOLDS:
        base=v3_replay(x,sig,f,V3Config("fixed5","full5","all"),st);baseline[f]=metrics(base)
    for n,z in variants.items():
        comparison[n]={}
        for f in FOLDS:
            t,counts=run_schedule(x,build_plans(x,sig,cf,f,z),cf)
            t.to_csv(a.out/f"{f}_{n}.csv",index=False)
            comparison[n][f]=dict(costs={str(b):metrics(t,b) for b in (0,1,2,4)},dispositions=counts)
    audit={}
    if a.tick_audit:
        needed=set();planned={}
        for n,z in variants.items():
            ps=build_plans(x,sig,cf,"holdout",z);planned[n]=ps
            for _,p,_,_ in ps:
                if p:needed.update(range(p[0],p[1]+1))
        print("raw candidate minutes",len(needed),flush=True)
        tape,meta=load_prices(a.data,x,needed);audit["checks"]=meta
        for n,ps in planned.items():
            t,counts=run_schedule(x,ps,cf,tape);t.to_csv(a.out/f"holdout_{n}_tick.csv",index=False)
            audit[n]=dict(costs={str(b):metrics(t,b) for b in (0,1,2,4)},dispositions=counts,
                mean_wait_minutes=round(float(t.wait_minutes.mean()),3) if len(t) else None,
                mean_entry_distance=round(float(t.entry_distance.mean()),3) if len(t) else None,
                mean_initial_risk=round(float(t.risk.mean()),3) if len(t) else None,
                retest_entries=int((t.entry_kind=="retest").sum()) if len(t) else 0)
    summary=dict(candidates=len(candidates),eligible_count=len(eligible),selection=winner,selected_key=key(cfg),
        comparison=comparison,v2_baseline_ohlc=baseline,tick_audit=audit,promotion_allowed=False,
        limitations=["November retrospective, already inspected; no fresh month. Retest after closed V2 confirmation, original sweep frozen.",
         "Market-entry proxy at next observed open only if within distance and not invalidated; no resting limit fill. Entry price gate assumes execution without latency.",
         "At most one pending setup or position; 60-minute holding from entry; weekdays UTC. 5-point target, fixed 5 or structural risk 1.5–5.",
         "OHLC adverse-first; final selected and prespecified comparators raw replay. 2bps per side assumed costs, no fee verification, queue, funding or impact."])
    (a.out/"summary.json").write_text(json.dumps(summary,indent=2))
    print(json.dumps(summary,indent=2),flush=True)
if __name__=="__main__":main()
