"""November-only regime-routed strategy and structural exit research."""
import argparse,json,sys
from pathlib import Path
from dataclasses import dataclass,asdict
from itertools import product
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from discover import features,FOLDS,COST
from v2.run import make_signals,market_structure,gaps,recent
from v3.run import Config as V3Config,replay as v3_replay,metrics,RULE
from exit_analysis.run import ctc_price,load_prices

HORIZON=60
ROUTES=("trend","range","breakout","reversal")

@dataclass(frozen=True)
class Config:
    filter: str
    management: str

def classify_regime(x):
    """Vectorized equivalent of original regime efficiency/volatility rules.
    Archetype: expansion+efficiency>0.25 => breakout; otherwise trend,
    balanced range, transition/choppy reversal. All completed bars."""
    c=x.close; tr=pd.concat([x.high-x.low,(x.high-c.shift()).abs(),(x.low-c.shift()).abs()],axis=1).max(axis=1)
    atr=tr.rolling(20).mean()
    base=tr.shift(20).rolling(40).median()
    path=c.diff().abs().rolling(20).sum(); net=c-c.shift(20)
    efficiency=abs(net)/path.where(path>0); efficiency=efficiency.where(path!=0,0.)
    ratio=atr/base.where(base>0)
    ratio.iloc[:60]=np.nan
    bull=(efficiency>=.55)&(net>=2*atr)&(atr>0)&ratio.notna()
    bear=(efficiency>=.55)&(net<=-2*atr)&(atr>0)&ratio.notna()
    expansion=ratio>=1.5
    route=np.select([expansion&(efficiency>.25),bull|bear,(efficiency<=.25)&~expansion&ratio.notna(),
                    ratio.notna()&efficiency.notna()],
                   ["breakout","trend","range","reversal"],default="unknown")
    return pd.DataFrame(dict(route=route,bull=bull,bear=bear,efficiency=efficiency,vol_ratio=ratio),index=x.index)

def route_signals(x):
    reg=classify_regime(x); st=market_structure(x); zones=gaps(x)
    c,o,h,l=(x[k] for k in ("close","open","high","low"))
    hi=h.shift().rolling(20).max();lo=l.shift().rolling(20).min()
    # Trend route: aligned trend, 3-bar directional pullback and reclaim,
    # or breakout of two previously confirmed trend-line pivots.
    pull_l=(c.shift(3)>c.shift(2))&(c.shift(2)>c.shift())&(c>h.shift())&(c>o)
    pull_s=(c.shift(3)<c.shift(2))&(c.shift(2)<c.shift())&(c<l.shift())&(c<o)
    tl_l=(c>st.resistance_line.shift())&(c.shift()<=st.resistance_line.shift(2))
    tl_s=(c<st.support_line.shift())&(c.shift()>=st.support_line.shift(2))
    range_l=(l<lo)&(c>lo)&(c<hi)&(c>o)
    range_s=(h>hi)&(c<hi)&(c>lo)&(c<o)
    body=(c-o).abs().shift().rolling(20).median()
    break_l=(c>hi)&(c-o>=1.5*body)&(body>0)
    break_s=(c<lo)&(o-c>=1.5*body)&(body>0)
    # Reversal route: 60m sweep, displacement, then FVG/IFVG/BPR retest.
    near_l=recent((l<x.lo60)&(c>x.lo60),15); near_s=recent((h>x.hi60)&(c<x.hi60),15)
    dis_l=(c-o>.8*x.atr.shift())&(c>h.shift().rolling(5).max())
    dis_s=(o-c>.8*x.atr.shift())&(c<l.shift().rolling(5).min())
    seq_l=recent(near_l&dis_l,15);seq_s=recent(near_s&dis_s,15)
    zone_l=zones.fvg_l|zones.ifvg_l|zones.bpr_l
    zone_s=zones.fvg_s|zones.ifvg_s|zones.bpr_s
    pairs={"trend":(reg.bull&(pull_l|tl_l),reg.bear&(pull_s|tl_s)),
           "range":(range_l,range_s),"breakout":(break_l,break_s),
           "reversal":(seq_l&zone_l,seq_s&zone_s)}
    signal=np.zeros(len(x),dtype=int)
    route=reg.route.to_numpy()
    for name,(a,b) in pairs.items():
        mask=(route==name)
        val=np.where(a&~b,1,np.where(b&~a,-1,0))
        signal[mask]=val[mask]
    flow=np.where((signal==1)&(x.flow>.12)|(signal==-1)&(x.flow<-.12),signal,0)
    return {"simple":signal,"flow":flow},reg,st

def plans(x,sig,fold,cfg,st):
    start,end=(pd.Timestamp(v,tz="UTC") for v in FOLDS[fold])
    t=x.index; o=x.open.to_numpy(); atr=x.atr.to_numpy()
    hi,lo=st.pivot_hi.to_numpy(),st.pivot_lo.to_numpy()
    for i in np.flatnonzero(sig):
        e=i+1;last=i+HORIZON
        if last>=len(t) or t[i]<start or t[last]>=end or any(t[j].weekday()>=5 for j in (i,e,last)):continue
        d=int(sig[i]); entry=float(o[e])
        if cfg.management=="structural_1r":
            level=lo[i] if d==1 else hi[i]
            if not np.isfinite(level) or not np.isfinite(atr[i]):continue
            stop=float(level-d*max(.1,.1*atr[i]))
            risk=d*(entry-stop)
            if risk<1.5 or risk>8 or risk<=d*(ctc_price(entry,d)-entry):continue
        else: stop=entry-d*5
        yield e,last,d,entry,stop

def execute(x,p,reg,st,cfg,tape=None):
    """1R full control or half at 1R; fee-adjusted CTC immediately,
    confirmed-pivot trail only after a completed minute; hard 2R cap.
    For OHLC, stop first and same-minute TP1->CTC adverse-first ambiguity."""
    e,last,d,entry,initial=p
    r=d*(entry-initial); goal=r; cap=2*r
    partial=cfg.management!="fixed_full5"
    stop=-r; floor=d*(ctc_price(entry,d)-entry); remain=1.; first=False; first_index=None
    fills=[]; ambiguous=False
    o,h,l,c=(x[k].to_numpy() for k in ("open","high","low","close"))
    pivot=(st.pivot_lo if d==1 else st.pivot_hi).to_numpy()
    atr=x.atr.to_numpy()
    def book(k,move,qty,reason):
        nonlocal remain
        fills.append(dict(minute=x.index[k].isoformat(),price=float(entry+d*move),qty=qty,reason=reason));remain-=qty
    if tape is not None and abs(tape[e][0]-entry)>1e-7:raise ValueError("raw entry mismatch")
    for k in range(e,last+1):
        target=cap if first else goal
        if tape is None:
            adverse=d*((l[k] if d==1 else h[k])-entry)
            favorable=d*((h[k] if d==1 else l[k])-entry)
            if adverse<=stop+1e-8:
                ambiguous|=bool(favorable>=target-1e-8)
                book(k,min(stop,d*(o[k]-entry)),remain,"runner_stop" if first else "stop");break
            if favorable>=target-1e-8:
                if not first:
                    book(k,goal,.5 if partial else 1.,"tp1"); first=True; first_index=k
                    if not remain:break
                    stop=floor
                    if adverse<=stop:
                        # Unknown whether low/high preceded TP1: assume adverse after TP1.
                        ambiguous=True; book(k,stop,remain,"runner_stop");break
                    if favorable>=cap:
                        book(k,cap,remain,"tp2");break
                else:
                    book(k,cap,remain,"tp2");break
        else:
            moves=d*(tape[k]-entry); cursor=0
            while cursor<len(moves) and remain>0:
                target=cap if first else goal
                hit=np.flatnonzero((moves[cursor:]<=stop+1e-8)|(moves[cursor:]>=target-1e-8))
                if not len(hit):break
                j=cursor+int(hit[0]);value=float(moves[j])
                if value<=stop+1e-8:
                    book(k,value,remain,"runner_stop" if first else "stop");break
                if not first:
                    book(k,goal,.5 if partial else 1.,"tp1");first=True;first_index=k
                    if remain:stop=floor
                else:book(k,cap,remain,"tp2")
                cursor=j+1
            if not remain:break
        if first and remain:
            # Only NEW confirmed pivots after TP1. Do not retroactively trail.
            changed=k>first_index and (k==0 or pivot[k]!=pivot[k-1])
            if changed and np.isfinite(pivot[k]) and np.isfinite(atr[k]):
                level=pivot[k]-d*max(.1,.1*atr[k])
                candidate=d*(level-entry)
                if candidate<d*(c[k]-entry):stop=max(stop,floor,candidate)
        if k==last and remain:
            px=c[k] if tape is None else tape[k][-1]
            book(k,d*(px-entry),remain,"timeout")
    assert abs(remain)<1e-8
    out=sum(z["price"]*z["qty"] for z in fills)
    return dict(entry_time=x.index[e].isoformat(),exit_minute=x.index[k].isoformat(),
        entry_index=e,exit_index=k,side=d,entry=entry,exit=out,initial_stop=initial,risk=r,
        tp1=first,tp2=any(z["reason"]=="tp2" for z in fills),reason=fills[-1]["reason"],ambiguous=ambiguous,
        route=reg.route.iloc[e-1],legs=json.dumps(fills))

def replay(x,sig,fold,cfg,reg,st,tape=None):
    rows=[]; next_bar=0
    for p in plans(x,sig,fold,cfg,st):
        if p[0]<next_bar:continue
        row=execute(x,p,reg,st,cfg,tape)
        rows.append(row);next_bar=row["exit_index"]+1
    return pd.DataFrame(rows)

def main():
    p=argparse.ArgumentParser();p.add_argument("--data",type=Path,required=True);p.add_argument("--out",type=Path,required=True)
    p.add_argument("--tick-audit",action="store_true")
    a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    x=features(a.data)
    if len(x)!=43200 or str(x.index[0].date())!="2026-11-01" or str(x.index[-1].date())!="2026-11-30":raise ValueError("November only")
    signals,reg,st=route_signals(x)
    candidates=[]
    for f,mgmt in product(("simple","flow"),("fixed_full5","fixed_half","structural_1r")):
        cfg=Config(f,mgmt);s=signals[f]
        d=metrics(replay(x,s,"discovery",cfg,reg,st));v=metrics(replay(x,s,"validation",cfg,reg,st))
        candidates.append(dict(config=asdict(cfg),discovery=d,validation=v))
    enough=[z for z in candidates if min(z[k]["trades"] for k in ("discovery","validation"))>=20]
    eligible=[z for z in enough if min(z[k]["mean_net"] for k in ("discovery","validation"))>0]
    if not enough:raise RuntimeError("no adequately sampled candidates")
    winner=max(eligible or enough,key=lambda z:min(z[k]["mean_net"] for k in ("discovery","validation")))
    cfg=Config(**winner["config"]);sig=signals[cfg.filter]
    print("locked",winner,"eligible",len(eligible),flush=True)
    (a.out/"development_candidates.json").write_text(json.dumps(candidates,indent=2))
    results={};routes={};baseline={};audit={};v2=make_signals(x)[RULE]
    for fold in FOLDS:
        t=replay(x,sig,fold,cfg,reg,st);t.to_csv(a.out/f"{fold}_selected_trades.csv",index=False)
        results[fold]={str(b):metrics(t,b) for b in (0,1,2,4)}
        routes[fold]={k:metrics(g) for k,g in t.groupby("route")}
        base=v3_replay(x,v2,fold,V3Config("fixed5","full5","all"),st)
        baseline[fold]=metrics(base)
    # Explicit management architecture comparator (simple routed structural)
    # predeclared regardless of diagnostic choice, not used to reselect.
    common=Config("simple","structural_1r")
    common_result={}
    for fold in FOLDS:
        t=replay(x,signals["simple"],fold,common,reg,st)
        common_result[fold]=metrics(t)
        t.to_csv(a.out/f"{fold}_structural_trades.csv",index=False)
    if a.tick_audit:
        needed=set()
        for ss,cc in ((sig,cfg),(signals["simple"],common)):
            for e,last,*_ in plans(x,ss,"holdout",cc,st):needed.update(range(e,last+1))
        print("raw candidate windows",len(needed),flush=True)
        tape,meta=load_prices(a.data,x,needed)
        t=replay(x,sig,"holdout",cfg,reg,st,tape);t.to_csv(a.out/"holdout_tick_trades.csv",index=False)
        q=replay(x,signals["simple"],"holdout",common,reg,st,tape);q.to_csv(a.out/"holdout_structural_tick_trades.csv",index=False)
        audit=dict(checks=meta,selected={str(b):metrics(t,b) for b in (0,1,2,4)},
                   selected_routes={k:metrics(g) for k,g in t.groupby("route")},
                   structural={str(b):metrics(q,b) for b in (0,1,2,4)},
                   structural_routes={k:metrics(g) for k,g in q.groupby("route")},
                   structural_mean_initial_risk=round(float(q.risk.mean()),4) if len(q) else None)
    coverage={k:int(v) for k,v in reg.loc[x.index.weekday<5,"route"].value_counts().items()}
    summary=dict(version="regime_router",coverage_weekday_bars=coverage,candidates=len(candidates),
        eligible_count=len(eligible),selection=winner,results=results,selected_routes=routes,
        v2_baseline_ohlc=baseline,common_structural_ohlc=common_result,tick_audit=audit,promotion_allowed=False,
        limitations=["November retrospective, previously inspected. All signals closed-bar; one position at a time; weekday UTC, 60m timeout.",
         "Structural risk 1.5–8 points and greater than estimated round-trip CTC distance, target 1R variable, half at 1R, fee-aware CTC, new confirmed pivot trailing, hard 2R cap. Fixed control risk 5.",
         "OHLC same-bar stop-first and TP1-to-CTC adverse-first approximation; raw replay assumes zero stop update latency and target limit fill.",
         "2 bps per side assumed; no queue, impact, funding or verified account fee. No promotion."])
    (a.out/"summary.json").write_text(json.dumps(summary,indent=2))
    print(json.dumps(summary,indent=2),flush=True)
if __name__=="__main__":main()
