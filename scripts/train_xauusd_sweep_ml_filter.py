#!/usr/bin/env python3
"""Research-only ML trade-quality filter for the existing sweep setup candidates.

The deterministic SMC setup generator is unchanged. A regularized logistic model
scores candidates; it does not forecast raw prices or place orders.
"""
import bisect, json, math, statistics
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import roc_auc_score, brier_score_loss
import run_xauusd_sweep_scalp_backtest as base

COST = base.SPREAD_POINTS
TARGET = 5
FEATURE_NAMES = ["direction","sweep_depth_atr5","displacement_body_ratio",
 "displacement_atr1","fvg_width_atr1","stop_distance_atr5",
 "h1_ema_spread_atr1h","m15_alignment","hour_sin","hour_cos"]

def make_features(s, bars):
    m1,m5,m15,h1=(bars[k] for k in ("1m","5m","15m","1h"))
    t1=[x["time"] for x in m1]; t5=[x["time"] for x in m5]
    t15=[x["time"] for x in m15]; th=[x["time"] for x in h1]
    i1=bisect.bisect_left(t1,s["entry_time"]); it=bisect.bisect_left(t1,s["trigger_time"])
    i5=bisect.bisect_left(t5,s["sweep_time"])
    i15=bisect.bisect_right(t15,s["entry_time"]-900)-1
    ih=bisect.bisect_right(th,s["entry_time"]-3600)-1
    if min(i1,it,i5)<20 or ih<55: return None
    a5=base.atr(m5[max(0,i5-14):i5+1])
    a1=base.atr(m1[max(0,it-15):it+1])
    a1h=base.atr(h1[max(0,ih-14):ih+1])
    if min(a5,a1,a1h)<=1e-9:return None
    trig=m1[it]; body=abs(trig["close"]-trig["open"])
    prior=m1[max(0,it-20):it]
    avg_body=sum(abs(x["close"]-x["open"]) for x in prior)/len(prior)
    recent_h=[x["close"] for x in h1[max(0,ih-59):ih+1]]
    e20,e50=base.ema(recent_h,20),base.ema(recent_h,50)
    if e20 is None or e50 is None:return None
    align=0
    if i15>=24:
        c15=[x["close"] for x in m15[max(0,i15-39):i15+1]]
        e15=base.ema(c15,20)
        b15="bullish" if c15[-1]>e15 else "bearish" if c15[-1]<e15 else "neutral"
        align=1 if b15==s["direction"] else -1 if b15 not in ("neutral",s["direction"]) else 0
    depth=abs(s["sweep_extreme"]-s["sweep_level"])
    hour=datetime.fromtimestamp(s["entry_time"],timezone.utc).hour
    return [1 if s["direction"]=="bullish" else -1, depth/a5,
      body/max(avg_body,1e-9),body/a1,(s["fvg_high"]-s["fvg_low"])/a1,
      s["stop_distance"]/a5,(e20-e50)/a1h,align,
      math.sin(2*math.pi*hour/24),math.cos(2*math.pi*hour/24)]

def stats(trades, days):
    return base.metrics(trades, days)

def model_metrics(trades, probs, threshold, days):
    chosen=[t for t,p in zip(trades,probs) if p>=threshold]
    y=[1 if t["net_points"]>0 else 0 for t in trades]
    return {"threshold":round(float(threshold),3),"selected":len(chosen),
      "coverage_pct":round(100*len(chosen)/len(trades),1) if trades else 0,
      "selected_metrics":stats(chosen,days),
      "brier_score":round(float(brier_score_loss(y,probs)),4) if len(set(y))>1 else None,
      "roc_auc":round(float(roc_auc_score(y,probs)),4) if len(set(y))>1 else None}

def main():
    bars={tf:base.load(tf) for tf in base.TFSEC}
    setups=base.find_setups(bars)
    trades=base.evaluate(setups,bars["1m"],TARGET,COST)
    split=bars["1m"][int(len(bars["1m"])*0.7)]["time"]
    X=[]; usable=[]
    bytime={s["entry_time"]:s for s in setups}
    for tr in trades:
        f=make_features(bytime[tr["entry_time"]],bars)
        if f is not None:X.append(f);usable.append(tr)
    X=np.asarray(X,dtype=float); y=np.asarray([int(t["net_points"]>0) for t in usable],dtype=int)
    dev_idx=[i for i,t in enumerate(usable) if t["entry_time"]<split]
    oos_idx=[i for i,t in enumerate(usable) if t["entry_time"]>=split]
    # Chronological inner holdout within development: first 75% train, final 25% select threshold.
    inner_cut=dev_idx[int(len(dev_idx)*0.75)]
    train_idx=[i for i in dev_idx if usable[i]["entry_time"]<usable[inner_cut]["entry_time"]]
    val_idx=[i for i in dev_idx if usable[i]["entry_time"]>=usable[inner_cut]["entry_time"]]
    def fit(indices):
        if len(set(y[indices]))<2: raise RuntimeError("Training fold contains only one outcome class")
        model=make_pipeline(StandardScaler(),LogisticRegression(C=0.3,max_iter=3000,solver="liblinear",random_state=17))
        model.fit(X[indices],y[indices]);return model
    first=fit(train_idx)
    valp=first.predict_proba(X[val_idx])[:,1]
    # Threshold selected only on the late development validation slice.
    candidates=[]
    for th in (0.40,0.45,0.50,0.55,0.60,0.65,0.70):
        chosen=[usable[i] for i,p in zip(val_idx,valp) if p>=th]
        if len(chosen)>=8:
            candidates.append((sum(t["r_net"] for t in chosen),len(chosen),th))
    selected=max(candidates,key=lambda z:(z[0],-z[1]))[2] if candidates else 0.5
    final=fit(dev_idx)
    oosp=final.predict_proba(X[oos_idx])[:,1]
    oost=[usable[i] for i in oos_idx]
    oosdays=max(1,(bars["1m"][-1]["time"]-split)//86400+1)
    valdays=max(1,(usable[val_idx[-1]]["entry_time"]-usable[val_idx[0]]["entry_time"])//86400+1)
    result={"model":"StandardScaler + L2 LogisticRegression (C=0.3)",
      "task":"Probability that a deterministic 5-point sweep candidate has positive net P&L after 0.63-point assumed spread",
      "features":FEATURE_NAMES,"candidate_count":len(setups),"usable_labeled_trades":len(usable),
      "class_counts":{"profitable":int(y.sum()),"not_profitable":int(len(y)-y.sum())},
      "chronological_split_utc":datetime.fromtimestamp(split,timezone.utc).isoformat(),
      "folds":{"inner_train":len(train_idx),"inner_validation":len(val_idx),"development_refit":len(dev_idx),"untouched_oos":len(oos_idx)},
      "threshold_selection":"Choose threshold maximizing validation sum of net R, among thresholds selecting >=8 validation trades. No OOS tuning.",
      "selected_threshold":selected,
      "baseline_oos_all_candidates":stats(oost,oosdays),
      "inner_validation_model":model_metrics([usable[i] for i in val_idx],valp,selected,valdays),
      "oos_model":model_metrics(oost,oosp,selected,oosdays),
      "limitations":["Only about 215 candidate trades exist; effective training sample is small.",
        "Single chronological holdout; results are exploratory, not evidence of robust generalization.",
        "OHLC-only labels and assumed spread; no historical bid/ask, commissions, swaps or slippage.",
        "Logistic model is intentionally simple; no deep learning or large tree ensemble on this sample.",
        "Features are calculated at/ before entry; labels use subsequent trade outcome."]}
    out=Path("reports/xauusd_sweep_ml_filter.json");out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(result,indent=2))

if __name__=="__main__":main()
