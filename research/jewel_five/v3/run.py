"""V3 November-only execution and session research. No live orders."""
import argparse
import json
import sys
from pathlib import Path
from dataclasses import dataclass, asdict
from itertools import product
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from v2.run import make_signals, market_structure
from discover import features, FOLDS, COST

HORIZON=60
TARGET=5.
RULE="sweep_displacement_structure" # locked V2 entry
SESSIONS={"all":(0,24),"asia":(0,8),"europe":(8,13),"us":(13,21),"europe_us":(8,21)}

@dataclass(frozen=True)
class Config:
    stop: str
    exit: str
    session: str

def plans(x, signal, fold, cfg, structure):
    start,end=(pd.Timestamp(v,tz="UTC") for v in FOLDS[fold])
    t=x.index; o=x.open.to_numpy(); h=x.high.to_numpy(); l=x.low.to_numpy()
    atr=x.atr.to_numpy(); hi=structure.pivot_hi.to_numpy(); lo=structure.pivot_lo.to_numpy()
    hours=SESSIONS[cfg.session]
    # Last completed 5-minute swing range is another causal stop reference.
    hi5=x.high.rolling(5).max().to_numpy(); lo5=x.low.rolling(5).min().to_numpy()
    for i in np.flatnonzero(signal):
        e=i+1; last=e+HORIZON-1
        if last>=len(t) or t[i]<start or t[last]>=end or t[i].weekday()>=5 or t[e].weekday()>=5 or t[last].weekday()>=5:
            continue
        if not hours[0]<=t[e].hour<hours[1]: continue
        d=int(signal[i]); entry=float(o[e])
        if cfg.stop=="fixed5": stop=entry-d*5
        else:
            if cfg.stop in ("pivot","pivot_cost"):
                level=lo[i] if d==1 else hi[i]
            else:
                level=lo5[i] if d==1 else hi5[i]
            if not np.isfinite(level) or not np.isfinite(atr[i]): continue
            stop=float(level-d*max(.1,.1*atr[i]))
            risk=d*(entry-stop)
            if not 1.5<=risk<=8: continue
            if cfg.stop=="pivot_cost":
                # Cost-aware *payoff* filter, NOT a forecast of expectancy.
                # Estimated complete round-trip net first target / max stop loss.
                win=TARGET-COST*(entry+entry+d*TARGET)/10000
                loss=risk+COST*(entry+stop)/10000
                if win/loss<.65: continue
        yield e,last,d,entry,stop

def replay_one(x,p,cfg,tape=None):
    e,last,d,entry,initial_stop=p
    o,h,l,c=(x[k].to_numpy() for k in ("open","high","low","close"))
    stop=initial_stop; tp=entry+d*TARGET; final=entry+d*10
    remain=1.; legs=[]; peak=entry; ambiguous=False
    def book(k,price,qty,reason):
        nonlocal remain
        legs.append((k,float(price),qty,reason)); remain-=qty
    for k in range(e,last+1):
        partial=cfg.exit=="partial_trail"
        if tape is None:
            # For each minute existing stop wins ties. Trailing updates
            # take effect only next minute; do not infer OHLC path.
            adverse=l[k] if d==1 else h[k]
            favorable=h[k] if d==1 else l[k]
            hit_stop=d*(adverse-stop)<=0
            first=not legs
            hit_tp=d*(favorable-(tp if first else final))>=0
            if hit_stop:
                ambiguous |= bool(hit_tp)
                fill=min(o[k],stop) if d==1 else max(o[k],stop)
                book(k,fill,remain,"stop"); break
            if first and hit_tp:
                book(k,tp,.5 if partial else 1.,"tp1")
                if not remain: break
                # TP2 is further in the same direction, so if stop not
                # touched and TP2 touched, both targets can fill.
                if d*(favorable-final)>=0:
                    book(k,final,remain,"tp2"); break
            elif not first and hit_tp:
                book(k,final,remain,"tp2"); break
            if remain and legs:
                peak=max(peak,favorable) if d==1 else min(peak,favorable)
        else:
            prices=tape.get(k)
            if prices is None or not len(prices): raise ValueError(f"missing raw tape at {x.index[k]}")
            move=d*(prices-stop)
            target=tp if not legs else final
            hit=np.flatnonzero((move<=1e-8)|(d*(prices-target)>=-1e-8))
            if len(hit):
                j=int(hit[0])
                if move[j]<=1e-8:
                    book(k,prices[j],remain,"stop"); break
                first=not legs
                book(k,target,.5 if first and partial else remain,"tp1" if first else "tp2")
                if not remain: break
                # First target hit; remainder still uses old stop until next bar.
                j2=np.flatnonzero((d*(prices[j:]-stop)<=1e-8)|(d*(prices[j:]-final)>=-1e-8))
                if len(j2):
                    n=j+int(j2[0])
                    if d*(prices[n]-stop)<=1e-8: book(k,prices[n],remain,"stop")
                    else: book(k,final,remain,"tp2")
                    break
                # Before partial, any earlier high cannot exceed target by
                # definition; after partial, use favorable trades only.
            if remain and legs:
                favorable=float(prices.max() if d==1 else prices.min())
                peak=max(peak,favorable) if d==1 else min(peak,favorable)
        if remain and legs:
            proposed=max(entry,peak-3.) if d==1 else min(entry,peak+3.)
            stop=max(stop,proposed) if d==1 else min(stop,proposed)
        if k==last and remain:
            book(k,c[k] if tape is None else tape[k][-1],remain,"timeout")
    assert abs(remain)<1e-9 and abs(sum(q for _,_,q,_ in legs)-1)<1e-9
    exit_price=sum(price*qty for _,price,qty,_ in legs)
    return dict(entry_time=x.index[e].isoformat(),exit_minute=x.index[legs[-1][0]].isoformat(),
                entry_index=e,exit_index=legs[-1][0],side=d,entry=entry,exit=exit_price,
                initial_stop=initial_stop,risk=d*(entry-initial_stop),tp1=any(reason=="tp1" for _,_,_,reason in legs),
                tp2=any(reason=="tp2" for _,_,_,reason in legs),
                reason=legs[-1][3],ambiguous=ambiguous,
                legs=json.dumps([dict(minute=x.index[k].isoformat(),price=price,qty=q,reason=r) for k,price,q,r in legs]))

def replay(x,signal,fold,cfg,structure,tape=None):
    result=[]; next_entry=0
    for p in plans(x,signal,fold,cfg,structure):
        if p[0]<next_entry: continue
        if tape is not None:
            actual=tape[p[0]][0]
            if abs(actual-p[3])>1e-7: raise ValueError("raw entry differs from minute open")
        trade=replay_one(x,p,cfg,tape)
        result.append(trade); next_entry=trade["exit_index"]+1
    return pd.DataFrame(result)

def metrics(t,bps=COST):
    if t.empty: return dict(trades=0,gross_points=0,net_points=0,mean_net=0,profit_factor=None,win_rate=0,targets=0,tp2=0,drawdown=0,ambiguous=0)
    gross=t.side*(t.exit-t.entry)
    net=gross-bps*(t.entry+t.exit)/10000 # weighted exit: fees on each partial size, no double-count.
    eq=np.r_[0,net.cumsum().to_numpy()]
    losses=-net[net<0].sum()
    return dict(trades=len(t),gross_points=round(float(gross.sum()),3),net_points=round(float(net.sum()),3),
        mean_net=round(float(net.mean()),4),profit_factor=round(float(net[net>0].sum()/losses),3) if losses else None,
        win_rate=round(float((net>0).mean()*100),2),targets=int(t.tp1.sum()),tp2=int(t.tp2.sum()),
        drawdown=round(float((np.maximum.accumulate(eq)-eq).max()),3),ambiguous=int(t.ambiguous.sum()))

def load_tape(root,x,needed):
    """Load only possible selected-signal windows, allowing full replay and
    recomputation of non-overlap if raw sequence differs from OHLC."""
    base=int(x.index[0].timestamp())//60
    slices={}; count=0
    wanted=np.zeros(len(x),bool); wanted[list(needed)]=True
    for path in sorted((root/"trades").glob("*.zip")):
        for chunk in pd.read_csv(path,usecols=["id","price","time"],chunksize=750000):
            idx=chunk.time.to_numpy()//60000-base
            valid=(idx>=0)&(idx<len(x))
            mask=valid.copy(); mask[valid]=wanted[idx[valid]]
            if not mask.any(): continue
            sub=chunk.loc[mask,["id","price"]].assign(bar=idx[mask])
            count+=len(sub)
            for bar,g in sub.groupby("bar",sort=False):
                slices.setdefault(int(bar),[]).append(g[["id","price"]].to_numpy())
    tape={}
    for bar,blocks in slices.items():
        arr=np.concatenate(blocks)
        tape[bar]=arr[np.argsort(arr[:,0],kind="stable"),1]
    missing=needed-set(tape)
    if missing: raise ValueError(f"missing {len(missing)} required raw minutes")
    return tape,dict(required_minutes=len(needed),covered_minutes=len(tape),raw_trades=count)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--data",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--tick-audit",action="store_true")
    a=p.parse_args(); a.out.mkdir(parents=True,exist_ok=True)
    x=features(a.data)
    if len(x)!=43200 or str(x.index[0].date())!="2026-11-01" or str(x.index[-1].date())!="2026-11-30":
        raise ValueError("requires November 2026 only")
    sig=make_signals(x)[RULE]; structure=market_structure(x)
    candidates=[]
    for stop,exit_style,session in product(("fixed5","pivot","swing5","pivot_cost"),("full5","partial_trail"),SESSIONS):
        cfg=Config(stop,exit_style,session)
        d=metrics(replay(x,sig,"discovery",cfg,structure)); v=metrics(replay(x,sig,"validation",cfg,structure))
        candidates.append(dict(config=asdict(cfg),discovery=d,validation=v))
    enough=[z for z in candidates if min(z[k]["trades"] for k in ("discovery","validation"))>=20]
    eligible=[z for z in enough if min(z[k]["mean_net"] for k in ("discovery","validation"))>0]
    if not enough: raise RuntimeError("no adequately sampled candidates")
    winner=max(eligible or enough,key=lambda z:min(z[k]["mean_net"] for k in ("discovery","validation")))
    cfg=Config(**winner["config"])
    print("locked",winner,"eligible",len(eligible),flush=True)
    (a.out/"development_candidates.json").write_text(json.dumps(candidates,indent=2))
    results={}
    for fold in FOLDS:
        t=replay(x,sig,fold,cfg,structure)
        t.to_csv(a.out/f"{fold}_trades.csv",index=False)
        results[fold]={str(b):metrics(t,b) for b in (0,1,2,4)}
    audit={}
    if a.tick_audit:
        # Lock selected configuration before evaluation. Load only raw
        # minutes needed for every possible holdout signal, not just OHLC exits.
        needed=set()
        for e,last,*_ in plans(x,sig,"holdout",cfg,structure): needed.update(range(e,last+1))
        print("full raw audit for possible minutes",len(needed),flush=True)
        tape,meta=load_tape(a.data,x,needed)
        q=replay(x,sig,"holdout",cfg,structure,tape)
        q.to_csv(a.out/"holdout_tick_trades.csv",index=False)
        audit=dict(checks=meta,cost_sensitivity={str(b):metrics(q,b) for b in (0,1,2,4)})
    summary=dict(version="V3",entry=RULE,candidates=len(candidates),eligible_count=len(eligible),selection=winner,
                 results=results,tick_audit=audit,folds=FOLDS,promotion_allowed=False,
                 note="November only, retrospective comparison. Raw selected holdout replay covers every possible trade window. No independent month, queue, latency, funding or market impact.")
    (a.out/"summary.json").write_text(json.dumps(summary,indent=2))
    print(json.dumps(summary,indent=2),flush=True)
if __name__=="__main__": main()
