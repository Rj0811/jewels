"""November V2 losing-trade forensics and exact-tape 1R half-booking experiments."""
import argparse,json,sys
from pathlib import Path
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from discover import features,FOLDS,COST
from v2.run import make_signals,market_structure
from v3.run import Config,plans,metrics,RULE

CFG=Config("fixed5","full5","all")
STYLES=("full_1r","half_ctc_2r","half_ctc_trail_2r","half_ctc_trail_uncapped")
FOLDS_TO_RUN=("discovery","validation","holdout")

def ctc_price(entry,side,bps=COST):
    f=bps/10000
    return entry*(1+side*f)/(1-side*f)

def load_prices(root,x,needed):
    """Price order from raw trade IDs; retain only candidate windows."""
    wanted=np.zeros(len(x),bool); wanted[list(needed)]=True
    base=int(x.index[0].timestamp())//60
    parts={}; n=0; last_id=-1
    for path in sorted((root/"trades").glob("*.zip")):
        for chunk in pd.read_csv(path,usecols=["id","price","time"],chunksize=750000):
            ids=chunk.id.to_numpy()
            if ids[0]<=last_id or np.any(np.diff(ids)<=0):
                raise ValueError("raw trade archive is not strictly ID ordered")
            last_id=ids[-1]
            idx=chunk.time.to_numpy()//60000-base
            valid=(idx>=0)&(idx<len(x)); mask=valid.copy(); mask[valid]=wanted[idx[valid]]
            if not mask.any(): continue
            a=idx[mask]; prices=chunk.price.to_numpy()[mask]; n+=len(prices)
            cuts=np.r_[0,np.flatnonzero(np.diff(a))+1,len(a)]
            for i,j in zip(cuts[:-1],cuts[1:]):
                parts.setdefault(int(a[i]),[]).append(prices[i:j].copy())
    tape={k:np.concatenate(v) if len(v)>1 else v[0] for k,v in parts.items()}
    if needed-set(tape): raise ValueError("missing required tape")
    return tape,dict(raw_trades=int(n),covered_minutes=len(tape),required_minutes=len(needed))

def exact_trade(x,p,style,tape):
    e,last,d,entry,initial=p
    if abs(tape[e][0]-entry)>1e-7: raise ValueError("entry differs from candle open")
    r=d*(entry-initial); target=r; target2=2*r
    ctc_move=d*(ctc_price(entry,d)-entry)
    stop=-r; remain=1.; first=False; peak=0.; trough=0.; legs=[]; first_index=None; runner_peak=0.
    partial=style!="full_1r"
    trail="trail" in style; cap="uncapped" not in style
    def book(k,move,size,reason):
        nonlocal remain
        legs.append(dict(minute=x.index[k].isoformat(),price=float(entry+d*move),qty=size,reason=reason))
        remain-=size
    for k in range(e,last+1):
        # Stop activation at first TP print; trail improvements use prior completed
        # minute, not the unordered high/low path. CTC execution may gap.
        moves=d*(tape[k]-entry)
        cursor=0
        while cursor<len(moves) and remain>0:
            target_move=(target if not first else target2 if cap else np.inf)
            part=moves[cursor:]
            hits=np.flatnonzero((part<=stop+1e-8)|(part>=target_move-1e-8))
            end=int(hits[0])+1 if len(hits) else len(part)
            seen=part[:end]; peak=max(peak,float(seen.max())); trough=min(trough,float(seen.min()))
            if first: runner_peak=max(runner_peak,float(seen.max()))
            if not len(hits): break
            j=cursor+int(hits[0]); value=float(moves[j])
            if value<=stop+1e-8:
                book(k,value,remain,"stop" if not first else "runner_stop"); break
            if not first:
                book(k,target,.5 if partial else 1.,"tp1")
                first=True; first_index=k; runner_peak=max(runner_peak,value)
                if not remain: break
                stop=ctc_move # fee-aware CTC, effective on subsequent prints
            else:
                book(k,target2,remain,"tp2"); break
            cursor=j+1
        if remain<=0: break
        if first and trail: stop=max(stop,ctc_move,runner_peak-3.)
        if k==last:
            book(k,float(moves[-1]),remain,"timeout"); break
    assert abs(remain)<1e-8
    exit_price=sum(z["price"]*z["qty"] for z in legs)
    return dict(entry_index=e,exit_index=k,entry_time=x.index[e].isoformat(),exit_minute=x.index[k].isoformat(),
        side=d,entry=entry,exit=exit_price,initial_stop=initial,risk=r,tp1=first,
        tp2=any(z["reason"]=="tp2" for z in legs),reason=legs[-1]["reason"],ambiguous=False,
        mfe=peak,mae=-trough,minutes=k-e+1,ctc_price=ctc_price(entry,d),runner_peak=runner_peak,
        legs=json.dumps(legs))

def replay_style(x,ps,style,tape):
    trades=[]; next_entry=0
    for p in ps:
        if p[0]<next_entry: continue
        t=exact_trade(x,p,style,tape)
        trades.append(t); next_entry=t["exit_index"]+1
    return pd.DataFrame(trades)

def loss_analysis(t,x):
    t=t.copy(); t["gross"]=t.side*(t.exit-t.entry)
    t["net"]=t.gross-COST*(t.entry+t.exit)/10000
    neg=t[t.net<0].copy()
    bins=[0,1,2,3,4,5,np.inf]
    hist=pd.cut(neg.mfe,bins,right=False,include_lowest=True).value_counts(sort=False)
    # Description only; these variables correlate with outcomes, do not explain causes.
    groups={}
    for label,mask in {"long":t.side==1,"short":t.side==-1,
        "asia_00_08":pd.to_datetime(t.entry_time).dt.hour.lt(8),
        "europe_08_13":pd.to_datetime(t.entry_time).dt.hour.between(8,12),
        "us_13_21":pd.to_datetime(t.entry_time).dt.hour.between(13,20),
        "late_21_24":pd.to_datetime(t.entry_time).dt.hour.ge(21)}.items():
        g=t[mask]; groups[label]=metrics(g)
    # Capture entry conditions from completed signal candle preceding entry.
    cols=["atr","flow","depth","volume_ratio","oi_change","basis"]
    f=x.iloc[t.entry_index.to_numpy()-1][cols].reset_index(drop=True)
    f["flow"]=f.flow*t.side.to_numpy(); f["depth"]=f.depth*t.side.to_numpy(); f["basis"]=f.basis*t.side.to_numpy()
    f["net"]=t.net.to_numpy()
    medians={k:{col:round(float(g[col].median()),6) for col in cols}
             for k,g in [("net_winners",f[f.net>0]),("net_losers",f[f.net<0])]}
    return dict(net_losers=len(neg),loss_reasons=neg.reason.value_counts().to_dict(),
                gross_positive_but_net_negative=int(((neg.gross>0)).sum()),
                losing_mfe_bins={str(k):int(v) for k,v in hist.items()},
                losses_with_mfe_ge_2=int((neg.mfe>=2).sum()),losses_with_mfe_ge_4=int((neg.mfe>=4).sum()),
                loss_duration_le_5min=int((neg.minutes<=5).sum()),
                median_loss_mfe=round(float(neg.mfe.median()),3),median_loss_mae=round(float(neg.mae.median()),3),
                groups=groups,entry_feature_medians=medians)

def main():
    p=argparse.ArgumentParser(); p.add_argument("--data",type=Path,required=True);p.add_argument("--out",type=Path,required=True)
    a=p.parse_args(); a.out.mkdir(parents=True,exist_ok=True)
    x=features(a.data)
    if len(x)!=43200 or str(x.index[0].date())!="2026-11-01" or str(x.index[-1].date())!="2026-11-30": raise ValueError("November only")
    sig=make_signals(x)[RULE]; structure=market_structure(x)
    pp={f:list(plans(x,sig,f,CFG,structure)) for f in FOLDS_TO_RUN}
    needed=set()
    for ps in pp.values():
        for e,last,*_ in ps: needed.update(range(e,last+1))
    print("raw tape windows",len(needed),flush=True)
    tape,meta=load_prices(a.data,x,needed)
    print("raw tape loaded",meta,flush=True)
    results={}; baseline=[]; alltrades={s:[] for s in STYLES}; matched=[]
    for fold,ps in pp.items():
        results[fold]={}
        for s in STYLES:
            t=replay_style(x,ps,s,tape); t["fold"]=fold; alltrades[s].append(t)
            t.to_csv(a.out/f"{fold}_{s}.csv",index=False)
            results[fold][s]={str(b):metrics(t,b) for b in (0,1,2,4)}
            if s=="full_1r":
                baseline.append(t)
                # Same baseline entries: evaluate only 1R hits with hypothetical
                # runner; overlaps ignored for this conditional post-TP diagnostic.
                mapping={p[0]:p for p in ps}
                for z in t[t.tp1].itertuples():
                    for mode in STYLES[1:]:
                        q=exact_trade(x,mapping[z.entry_index],mode,tape)
                        q["style"]=mode;q["fold"]=fold;matched.append(q)
    whole={s:pd.concat(ts,ignore_index=True) for s,ts in alltrades.items()}
    results["all_november"]={s:{str(b):metrics(t,b) for b in (0,1,2,4)} for s,t in whole.items()}
    diag=loss_analysis(pd.concat(baseline,ignore_index=True),x)
    mt=pd.DataFrame(matched)
    mt.to_csv(a.out/"matched_1r_winners.csv",index=False)
    conditional={}
    for s,g in mt.groupby("style"):
        net=g.side*(g.exit-g.entry)-COST*(g.entry+g.exit)/10000
        baseline_net=5-COST*(2*g.entry+g.side*5)/10000
        diff=net-baseline_net
        conditional[s]=dict(matched_entries=len(g),reached_2r=int(g.tp2.sum()),
             runner_stop=int((g.reason=="runner_stop").sum()),improved_vs_full=int((diff>1e-8).sum()),
             worse_vs_full=int((diff< -1e-8).sum()),equal=int((abs(diff)<=1e-8).sum()),net_difference=round(float(diff.sum()),3),
             mean_difference=round(float(diff.mean()),4),max_runner_peak=round(float(g.runner_peak.max()),3))
    summary=dict(raw_audit=meta,entry_rule=RULE,stops="fixed 5 point, half at 1R; CTC fee-adjusted after first hit; trail 3 points at next minute",cost_bps_per_side=COST,
        results=results,loss_analysis=diag,conditional_runner_analysis=conditional,
        note="November retrospective. Raw price path assumes zero latency for CTC move and target fill at limit; no queue, spread decomposition, funding or market impact. Matched-entry diagnostic not a portfolio.")
    (a.out/"summary.json").write_text(json.dumps(summary,indent=2))
    print(json.dumps(summary,indent=2),flush=True)

if __name__=="__main__": main()
