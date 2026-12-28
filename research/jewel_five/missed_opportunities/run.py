"""Adapt JEWEL's original historical missed-setup scanner to V2 November research."""
import argparse
import hashlib
import sys
import json
from pathlib import Path
from collections import Counter
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from discover import features,FOLDS,COST
from v2.run import make_signals,market_structure,recent
from v3.run import Config,replay,metrics,RULE

CFG=Config("fixed5","full5","all")
H=60
TARGET=5.

def eligible_indices(x):
    """Same UTC weekday, fold and 60-minute window constraints as V2."""
    t=x.index
    ok=[]
    for i in range(len(t)-H):
        e=i+1; last=i+H
        if t[i].weekday()>=5 or t[e].weekday()>=5 or t[last].weekday()>=5:continue
        for f,(a,b) in FOLDS.items():
            if pd.Timestamp(a,tz="UTC")<=t[i] and t[last]<pd.Timestamp(b,tz="UTC"):
                ok.append(i);break
    return np.asarray(ok,dtype=int)

def outcome_grid(x,ids):
    """Both hypothetical directions at every eligible next open. Stop-first
    when both barriers touched. These overlapping labels are not trade P&L."""
    o,h,l,c=(x[k].to_numpy() for k in ("open","high","low","close"))
    e=ids+1; entry=o[e]; chunks=[]
    for d in (1,-1):
        stop=entry-d*TARGET; tp=entry+d*TARGET
        exit_price=c[ids+H].copy()
        done=np.zeros(len(ids),bool); kind=np.full(len(ids),"timeout",dtype=object)
        duration=np.full(len(ids),H,dtype=int); both=np.zeros(len(ids),bool)
        for k in range(H):
            j=e+k
            stop_hit=(l[j]<=stop) if d==1 else (h[j]>=stop)
            target_hit=(h[j]>=tp) if d==1 else (l[j]<=tp)
            a=(~done)&stop_hit; b=(~done)&~stop_hit&target_hit
            both[a]=target_hit[a]
            exit_price[a]=np.minimum(o[j][a],stop[a]) if d==1 else np.maximum(o[j][a],stop[a])
            exit_price[b]=tp[b]; kind[a]="stop";kind[b]="target";duration[a|b]=k+1;done|=a|b
        gross=d*(exit_price-entry);net=gross-COST*(entry+exit_price)/10000
        chunks.append(pd.DataFrame(dict(bar=ids,side=d,outcome=kind,entry=entry,exit=exit_price,gross=gross,net=net,
                                        minutes=duration,ambiguous=both)))
    return pd.concat(chunks,ignore_index=True)

def stat(t):
    return dict(candidates=len(t),targets=int((t.outcome=="target").sum()),stops=int((t.outcome=="stop").sum()),
        timeouts=int((t.outcome=="timeout").sum()),net_positive=int((t.net>0).sum()),
        target_rate=round(float((t.outcome=="target").mean()*100),2) if len(t) else None,
        mean_net=round(float(t.net.mean()),4) if len(t) else None,
        ambiguous=int(t.ambiguous.sum()))

def stages(x,grid):
    c,o,h,l=(x[k] for k in ["close","open","high","low"])
    s=market_structure(x)
    near_l,near_s=recent((l<x.lo60)&(c>x.lo60),15),recent((h>x.hi60)&(c<x.hi60),15)
    dis_l=(c-o>.8*x.atr.shift())&(c>h.shift().rolling(5).max())
    dis_s=(o-c>.8*x.atr.shift())&(c<l.shift().rolling(5).min())
    ms_l=c>s.pivot_hi.shift(); ms_s=c<s.pivot_lo.shift()
    ids=grid.bar.to_numpy(); d=grid.side.to_numpy()
    near=np.where(d==1,near_l.to_numpy()[ids],near_s.to_numpy()[ids])
    dis=np.where(d==1,dis_l.to_numpy()[ids],dis_s.to_numpy()[ids])
    ms=np.where(d==1,ms_l.to_numpy()[ids],ms_s.to_numpy()[ids])
    return np.select([~near,near&~dis,near&dis&~ms],
                     ["no_recent_60m_sweep","no_displacement","no_confirmed_structure_break"],default="v2_signal")

def verify_original(original_dir):
    manifest=json.loads(Path(__file__).with_name("original_source_manifest.json").read_text())
    for name,expected in manifest["git_blob_shas"].items():
        raw=(original_dir/name).read_bytes()
        actual=hashlib.sha1(f"blob {len(raw)}\0".encode()+raw).hexdigest()
        if actual!=expected: raise ValueError(f"original source mismatch: {name}")
    return len(manifest["git_blob_shas"])

def audit_original(x,sig,ids,original_dir):
    """Use the original scanner, not a rewritten catalog. Supply V2 sides
    to its same-side suppression API; original native scan is separate.
    No original sealed campaign report or contract is read or altered."""
    verified=verify_original(original_dir)
    sys.path.insert(0,str(original_dir.resolve()))
    from historical_missed_opportunities import alternatives,CATALOG
    from historical_import import Candle
    from historical_timeframes import Frames
    from historical_strategy import scan
    frames=Frames(); eligible=set(ids.tolist())
    rows=[];orig=[];why_count=Counter();suppressed=0
    for i,(t,b) in enumerate(x.iterrows()):
        frames.advance(Candle(int(t.timestamp()),float(b.open),float(b.high),float(b.low),float(b.close),float(b.volume)))
        if i not in eligible:continue
        native,why=scan(frames,.01)
        why_count[why]+=1
        for n in native:
            orig.append(dict(bar=i,side=1 if n["side"]=="BUY" else -1,model=n["model"],zone=n["zone"]))
        v2=[dict(side="BUY" if sig[i]==1 else "SELL")] if sig[i] else []
        extra,count=alternatives(frames,v2,"v2_signal" if v2 else "v2_no_signal",.01)
        suppressed+=count
        for n in extra:
            rows.append(dict(bar=i,side=1 if n["side"]=="BUY" else -1,model=n["model"],
                             original_scan_reason=why,opposite_v2=bool(v2)))
        if i%5000==0:print("original scanner at candle",i,flush=True)
    return pd.DataFrame(rows),pd.DataFrame(orig),dict(original_native_scan_reasons=dict(why_count),same_side_suppressed=suppressed,
        original_catalog=dict(CATALOG),verified_original_source_files=verified)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--data",type=Path,required=True);p.add_argument("--out",type=Path,required=True)
    p.add_argument("--original-dir",type=Path,required=True,help="v3 directory from jewels-v3-binance-research branch")
    a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    x=features(a.data)
    if len(x)!=43200 or str(x.index[0].date())!="2026-11-01" or str(x.index[-1].date())!="2026-11-30":raise ValueError("November only")
    sig=make_signals(x)[RULE];structure=market_structure(x);ids=eligible_indices(x)
    grid=outcome_grid(x,ids)
    grid["signal_time"]=x.index[grid.bar]
    grid["stage"]=stages(x,grid)
    grid["native_side"]=sig[grid.bar]
    trades=[]
    for f in FOLDS:
        t=replay(x,sig,f,CFG,structure)
        if not t.empty:trades.extend(zip(t.entry_index-1,t.side))
    taken=set(trades)
    grid["disposition"]=["executed" if (i,d) in taken else "overlap_blocked" if n==d else
        "no_signal" if n==0 else "opposite_signal" for i,d,n in zip(grid.bar,grid.side,grid.native_side)]
    assert not ((grid.stage=="v2_signal")!=(grid.native_side==grid.side)).any()
    grid.to_csv(a.out/"all_hypothetical_labels.csv",index=False)
    results={k:stat(t) for k,t in grid.groupby("disposition")}
    gates={k:stat(t) for k,t in grid[grid.disposition.isin(["no_signal","opposite_signal"])].groupby("stage")}
    print("market scan",results,"stage breakdown",gates,flush=True)
    extra,orig,meta=audit_original(x,sig,ids,a.original_dir)
    extra=extra.merge(grid[["bar","side","signal_time","outcome","net","ambiguous"]],on=["bar","side"],validate="many_to_one")
    orig=orig.merge(grid[["bar","side","signal_time","outcome","net","ambiguous","disposition"]],on=["bar","side"],validate="many_to_one")
    extra.to_csv(a.out/"original_missed_catalog.csv",index=False);orig.to_csv(a.out/"original_native_catalog.csv",index=False)
    alternative={k:stat(t) for k,t in extra.groupby("model")}
    old_native={k:stat(t) for k,t in orig.groupby("model")}
    old_unique=orig.drop_duplicates(["bar","side"])
    meta.update(original_native_candidates=len(orig),original_native_unique_minute_side=len(old_unique),
                missed_catalog_candidates=len(extra),missed_catalog_unique_minute_side=len(extra.drop_duplicates(["bar","side"])))
    # One-position schedules; V2 priority; discard conflicting alternative direction.
    schedules={}
    for name in sorted(extra.model.unique()):
        ns=sig.copy()
        for i,g in extra[extra.model==name].groupby("bar"):
            if ns[i]==0 and g.side.nunique()==1:ns[i]=int(g.side.iloc[0])
        schedules[name]={}
        for f in FOLDS:
            t=replay(x,ns,f,CFG,structure)
            schedules[name][f]=metrics(t)
    baseline={f:metrics(replay(x,sig,f,CFG,structure)) for f in FOLDS}
    summary=dict(weekday_bars=int((x.index.weekday<5).sum()),eligible_signal_minutes=len(ids),hypothetical_directions=len(grid),
        disposition=results,no_same_side_gate_breakdown=gates,original_scanner=meta,original_missed_catalog=alternative,
        original_native_catalog=old_native,original_native_unique=stat(old_unique),
        original_native_zones_without_v2_same_side={k:stat(t) for k,t in orig[orig.disposition.isin(["no_signal","opposite_signal"])].drop_duplicates(["bar","side","zone"]).groupby("zone")},
        missed_catalog_unique=stat(extra.drop_duplicates(["bar","side"])),v2_baseline=baseline,
        v2_plus_catalog_schedules=schedules,
        limitations=["November retrospective, not independent. OHLC stop-first labels, no raw trade replay in this run.",
                     "Every eligible minute/direction includes overlapping hypothetical trades; a target label is not proof of a feasible or detectable opportunity.",
                     "Original scanner is imported from jewels-v3-binance-research, adapted to V2 native sides and fixed five-point labels; original contract CLI not rerun.",
                     "Cost assumes 2 bps per side; no queue, latency, funding or market impact. V2 priority and one position in combined schedules. No promotion."])
    (a.out/"summary.json").write_text(json.dumps(summary,indent=2))
    print(json.dumps(summary,indent=2),flush=True)
if __name__=="__main__":main()
