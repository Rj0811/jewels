"""V2 loss attribution and prespecified causal loss prevention; November only."""
import argparse,json,sys
from pathlib import Path
from dataclasses import dataclass,asdict
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from discover import features,FOLDS,COST
from v2.run import make_signals,market_structure
from v3.run import Config as V3Config,plans as v3_plans,metrics,RULE
from exit_analysis.run import ctc_price,load_prices

CFG=V3Config("fixed5","full5","all")
HORIZON=60

@dataclass(frozen=True)
class Config:
    name:str
    entry_filter:str="all"
    management:str="fixed5"

def context(x,sig):
    c,o,h,l=(x[k] for k in ("close","open","high","low"))
    d=pd.Series(sig,index=x.index)
    bar=pd.Series(np.arange(len(x)),index=x.index)
    sl=(l<x.lo60)&(c>x.lo60);ss=(h>x.hi60)&(c<x.hi60)
    last_l=bar.where(sl).ffill();last_s=bar.where(ss).ffill()
    sweep_low=l.where(sl).ffill();sweep_high=h.where(ss).ffill()
    anchor=pd.Series(np.where(d==1,sweep_low,sweep_high),index=x.index)
    age=np.where(d==1,bar-last_l,bar-last_s)
    hourly=c.resample("1h",label="right",closed="left").last()
    ema=hourly.ewm(span=8,adjust=False,min_periods=8).mean()
    hour_bias=(hourly-ema).reindex(x.index+pd.Timedelta(minutes=1),method="ffill").set_axis(x.index)
    # Headroom to prior 60-minute high/low, no positive obstruction if already broken.
    room=pd.Series(np.where(d==1,x.hi60-c,c-x.lo60),index=x.index)
    st=market_structure(x)
    pivot=pd.Series(np.where(d==1,st.pivot_hi.shift(),st.pivot_lo.shift()),index=x.index)
    hour=(x.index+pd.Timedelta(minutes=1)).hour
    cf=pd.DataFrame(dict(side=d,sweep_age=age,anchor=anchor,sweep_distance=d*(c-anchor),
        room60=room,hour_bias=d*hour_bias,body_atr=d*(c-o)/x.atr.shift(),
        atr=x.atr,flow=d*x.flow,depth=d*x.depth,volume_ratio=x.volume_ratio,
        oi_change=x.oi_change,pivot_break=d*(c-pivot),hour=hour,
        wick_ratio=np.where(d==1,h-c,c-l)/(h-l).replace(0,np.nan)),index=x.index)
    return cf

def masks(cf):
    # Finite preset hypotheses, not thresholds fitted to outcomes.
    return {"all":np.ones(len(cf),bool),
        "fresh_sweep":cf.sweep_age<=5,
        "sweep_distance_le5":cf.sweep_distance<=5,
        "no_near_opposing_level":(cf.room60>=5)|(cf.room60<=0),
        "aligned_hour":cf.hour_bias>0,
        "contrarian_hour":cf.hour_bias<0,
        "flow_aligned":cf.flow>.12,
        "flow_strong":cf.flow>.3,
        "depth_aligned":cf.depth>0,
        "volume_high":cf.volume_ratio>1.5,
        "body_not_extended":cf.body_atr<=2,
        "strong_body":cf.body_atr>=1.5,
        "low_terminal_wick":cf.wick_ratio<=.25,
        "atr_mid":cf.atr.between(1,2.5),
        "avoid_us_window":~cf.hour.between(13,20),
        "europe_only":cf.hour.between(8,12),
        "aligned_hour_headroom":(cf.hour_bias>0)&((cf.room60>=5)|(cf.room60<=0)),
        "fresh_flow":(cf.sweep_age<=5)&(cf.flow>.12)}

def configs():
    return [Config(k,k,"fixed5") for k in (
        "all","fresh_sweep","sweep_distance_le5","no_near_opposing_level","aligned_hour","contrarian_hour",
        "flow_aligned","flow_strong","depth_aligned","volume_high","body_not_extended","strong_body",
        "low_terminal_wick","atr_mid","avoid_us_window","europe_only","aligned_hour_headroom","fresh_flow")]+[
        Config("protect_ctc_after2",management="ctc2"),
        Config("protect_ctc_after3",management="ctc3"),
        Config("protect_ctc_after4",management="ctc4"),
        Config("cut_no_progress_5m",management="no_progress"),
        Config("sweep_anchor_stop",management="anchor_stop")]

def planned(x,sig,fold,cfg,cf,st):
    s=np.where(np.asarray(masks(cf)[cfg.entry_filter],bool),sig,0)
    for e,last,d,entry,stop in v3_plans(x,s,fold,CFG,st):
        if cfg.management=="anchor_stop":
            level=cf.anchor.iloc[e-1]
            if not np.isfinite(level):continue
            stop=float(level-d*max(.1,.1*x.atr.iloc[e-1]))
            risk=d*(entry-stop)
            if not 1.5<=risk<=8:continue
        yield e,last,d,entry,stop

def execute(x,p,cfg,tape=None):
    """Fixed +5 target. Initial stop unchanged except sweep anchor variant;
    immediate fee CTC after +2/3/4, or exit next open after no-progress condition.
    OHLC adverse-first if order uncertain; raw tape uses exact print order."""
    e,last,d,entry,initial=p; target=5.;stop=d*(initial-entry)
    floor=d*(ctc_price(entry,d)-entry); active=False
    activate=float(cfg.management[-1]) if cfg.management.startswith("ctc") else None
    # If CTC above activation (unusual price/cost), don't place unusable stop.
    if activate is not None and activate<=floor:activate=None
    o,h,l,c=(x[k].to_numpy() for k in ("open","high","low","close"))
    peak=0.;trough=0.;ambiguous=False;early=False
    if tape is not None and abs(tape[e][0]-entry)>1e-7:raise ValueError("raw entry mismatch")
    for k in range(e,last+1):
        op=d*((o[k] if tape is None else tape[k][0])-entry)
        if op<=stop+1e-8:move=op;reason="protected_stop" if active else "stop";break
        if op>=target-1e-8:move=target;reason="tp1";break
        if early:move=op;reason="early_no_progress";break
        if tape is None:
            adverse=d*((l[k] if d==1 else h[k])-entry);favorable=d*((h[k] if d==1 else l[k])-entry)
            if adverse<=stop+1e-8:
                ambiguous|=bool(favorable>=target or (activate is not None and not active and favorable>=activate))
                move=stop;reason="protected_stop" if active else "stop";break
            if activate is not None and not active and favorable>=activate:
                active=True;stop=floor
                # Unknown if CTC touch occurred before activation; conservative.
                if adverse<=stop:
                    ambiguous=True;move=stop;reason="protected_stop";break
            if favorable>=target:move=target;reason="tp1";break
            peak=max(peak,favorable);trough=min(trough,adverse)
        else:
            moves=d*(tape[k]-entry);cursor=0;closed=False
            while cursor<len(moves):
                threshold=activate if activate is not None and not active else target
                part=moves[cursor:]
                hit=np.flatnonzero((part<=stop+1e-8)|(part>=threshold-1e-8))
                upto=int(hit[0])+1 if len(hit) else len(part)
                seen=part[:upto];peak=max(peak,float(seen.max()));trough=min(trough,float(seen.min()))
                if not len(hit):break
                j=cursor+int(hit[0]);val=float(moves[j])
                if val<=stop+1e-8:
                    move=val;reason="protected_stop" if active else "stop";closed=True;break
                if activate is not None and not active:
                    active=True;stop=floor
                    if val>=target-1e-8:move=target;reason="tp1";closed=True;break
                    cursor=j+1
                else:move=target;reason="tp1";closed=True;break
            if closed:break
        # Decision only after five complete held candles; execution at following open.
        if cfg.management=="no_progress" and k-e==4 and peak<1 and d*(c[k]-entry)<-1:
            early=True
        if k==last:move=d*((c[k] if tape is None else tape[k][-1])-entry);reason="timeout";break
    return dict(entry_index=e,exit_index=k,entry_time=x.index[e].isoformat(),exit_minute=x.index[k].isoformat(),
                side=d,entry=entry,exit=entry+d*move,initial_stop=initial,risk=d*(entry-initial),
                tp1=reason=="tp1",tp2=False,reason=reason,ambiguous=ambiguous,protection_activated=active)

def replay(x,sig,fold,cfg,cf,st,tape=None):
    rows=[];next_bar=0
    for p in planned(x,sig,fold,cfg,cf,st):
        if p[0]<next_bar:continue
        t=execute(x,p,cfg,tape);rows.append(t);next_bar=t["exit_index"]+1
    return pd.DataFrame(rows)

def attribution(x,cf,baseline):
    t=baseline.copy(); t["gross"]=t.side*(t.exit-t.entry);t["net"]=t.gross-COST*(t.entry+t.exit)/10000
    f=cf.iloc[t.entry_index.to_numpy()-1].reset_index(drop=True)
    for col in f:
        if col!="side":t[col]=f[col].to_numpy()
    t["entry_sweep_distance"]=t.side*(t.entry-t.anchor)
    t["stop_inside_sweep"]=t.side*(t.initial_stop-t.anchor)>0
    t["exit_before_sweep"]=t.side*(t.exit-t.anchor)>0
    t["near_opposing_level"]=(t.room60>0)&(t.room60<5)
    cols=["sweep_age","entry_sweep_distance","room60","hour_bias","body_atr","atr","flow","depth","volume_ratio","pivot_break","wick_ratio"]
    groups={"net_winner":t[t.net>0],"net_loser":t[t.net<0]}
    med={k:{col:round(float(g[col].median()),4) for col in cols} for k,g in groups.items()}
    stop=t[(t.net<0)&(t.reason=="stop")]
    by={}
    for name,aa in {"stop_inside_sweep":t.stop_inside_sweep,"stop_at_or_beyond_sweep":~t.stop_inside_sweep,
            "near_opposing_level":t.near_opposing_level,"no_near_opposing_level":~t.near_opposing_level,
            "fresh_sweep":t.sweep_age<=5,"older_sweep":t.sweep_age>5,
            "aligned_hour":t.hour_bias>0,"contrarian_hour":t.hour_bias<0,
            "flow_strong":t.flow>.3,"flow_not_strong":t.flow<=.3,
            "extended_body":t.body_atr>2,"not_extended_body":t.body_atr<=2,
            "us_window":t.hour.between(13,20),"other_session":~t.hour.between(13,20)}.items():
        q=t[aa];by[name]=dict(trades=len(q),losses=int((q.net<0).sum()),
                  loss_rate=round(float((q.net<0).mean()*100),2) if len(q) else None,
                  mean_net=round(float(q.net.mean()),4) if len(q) else None)
    return t,dict(trades=len(t),losses=len(groups["net_loser"]),stop_losses=len(stop),
        stops_before_swept_level=int(stop.exit_before_sweep.sum()),stops_inside_sweep=int(stop.stop_inside_sweep.sum()),
        medians=med,groups=by)

def main():
    p=argparse.ArgumentParser();p.add_argument("--data",type=Path,required=True);p.add_argument("--out",type=Path,required=True)
    p.add_argument("--raw-baseline-dir",type=Path,required=True);p.add_argument("--tick-audit",action="store_true")
    a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    x=features(a.data)
    if len(x)!=43200 or str(x.index[0].date())!="2026-11-01" or str(x.index[-1].date())!="2026-11-30":raise ValueError("November only")
    sig=make_signals(x)[RULE];st=market_structure(x);cf=context(x,sig)
    # Audit prior full-month raw replay, not use outcome fields for entry filters.
    baseline=pd.concat([pd.read_csv(a.raw_baseline_dir/f"{f}_full_1r.csv") for f in FOLDS],ignore_index=True)
    if not (sig[baseline.entry_index.to_numpy()-1]==baseline.side.to_numpy()).all():raise ValueError("baseline signal mismatch")
    for i,row in baseline.iterrows():
        if abs(x.open.iloc[int(row.entry_index)]-row.entry)>1e-7:raise ValueError("baseline entry mismatch")
    audit,diag=attribution(x,cf,baseline)
    audit.to_csv(a.out/"baseline_trade_context.csv",index=False)
    candidates=[]
    for cfg in configs():
        d=metrics(replay(x,sig,"discovery",cfg,cf,st))
        v=metrics(replay(x,sig,"validation",cfg,cf,st))
        candidates.append(dict(config=asdict(cfg),discovery=d,validation=v))
    enough=[z for z in candidates if min(z[k]["trades"] for k in ("discovery","validation"))>=20]
    eligible=[z for z in enough if min(z[k]["mean_net"] for k in ("discovery","validation"))>0]
    winner=max(eligible or enough,key=lambda z:min(z[k]["mean_net"] for k in ("discovery","validation")))
    cfg=Config(**winner["config"]);print("locked",winner,"eligible",len(eligible),flush=True)
    (a.out/"development_candidates.json").write_text(json.dumps(candidates,indent=2))
    # Compare early CTC, structural stop and two predeclared entry filters.
    # Last two explicitly reported after reviewing descriptive whole-month audit; exploratory only, never reselect.
    comparators=[cfg,Config("protect_ctc_after3",management="ctc3"),Config("sweep_anchor_stop",management="anchor_stop"),
                 Config("sweep_distance_le5","sweep_distance_le5"),Config("body_not_extended","body_not_extended")]
    unique={z.name:z for z in comparators}
    comparison={}
    for n,z in unique.items():
        comparison[n]={}
        for f in FOLDS:
            t=replay(x,sig,f,z,cf,st);comparison[n][f]={str(b):metrics(t,b) for b in (0,1,2,4)}
    tick={}
    if a.tick_audit:
        needed=set()
        for z in unique.values():
            for e,last,*_ in planned(x,sig,"holdout",z,cf,st):needed.update(range(e,last+1))
        print("raw candidate minutes",len(needed),flush=True)
        tape,meta=load_prices(a.data,x,needed)
        tick["checks"]=meta
        for n,z in unique.items():
            q=replay(x,sig,"holdout",z,cf,st,tape);q.to_csv(a.out/f"holdout_{n}_tick.csv",index=False)
            tick[n]={str(b):metrics(q,b) for b in (0,1,2,4)}
            tick[n]["exit_reasons"]=q.reason.value_counts().to_dict()
    summary=dict(candidates=len(candidates),eligible_count=len(eligible),selection=winner,attribution=diag,
         comparisons=comparison,tick_audit=tick,promotion_allowed=False,
         limitations=["November retrospective; descriptions do not establish causation, overlapping histories may correlate.",
            "Filters fixed before this comparison; chooses by two development periods only. Distance/body comparator reporting motivated by whole-month attribution; exploratory, prior versions exposed final week.",
            "CTC immediately after +2/3/4 print, OHLC stop-first/adverse-first; 5m early exit next open if no progress.",
            "Anchor stop variable risk 1.5–8 points, target unchanged at +5. Fee modeled at 2 bps each side. No queue, latency, funding or impact."])
    (a.out/"summary.json").write_text(json.dumps(summary,indent=2))
    print(json.dumps(summary,indent=2),flush=True)
if __name__=="__main__":main()
