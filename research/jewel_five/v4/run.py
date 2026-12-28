"""V4: regularized outcome probability model on V2 entries. November research only."""
import argparse
import json
import sys
from pathlib import Path
import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.metrics import roc_auc_score, brier_score_loss
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from discover import features, FOLDS, COST
from v2.run import make_signals, market_structure
from v3.run import Config, plans, replay_one, replay, metrics, load_tape, RULE

CFG=Config("fixed5","full5","all")
# Predeclared threshold grid in expected NET points, after hypothetical costs.
THRESHOLDS=(-1.,-.5,-.25,0.,.25,.5,1.)
FOLDS.update({"train_early":("2026-11-01","2026-11-08"),
              "train_check":("2026-11-08","2026-11-15")})
FEATURE_NAMES=("atr","volume_ratio","body_atr","ret5_atr","trend_atr","signed_flow",
               "signed_depth","oi_change","signed_basis","signed_premium",
               "room_atr","utc_sin","utc_cos","direction")

def model_features(x,sig):
    """Every feature is available by signal candle close. No next open or future labels."""
    s=pd.Series(sig,index=x.index)
    atr=x.atr.replace(0,np.nan)
    hour=x.index.hour+x.index.minute/60
    # signed distance to prior high/low in favorable direction
    room=pd.Series(np.where(sig==1,x.hi60-x.close,x.close-x.lo60),index=x.index)
    m=pd.DataFrame(dict(atr=atr,volume_ratio=np.log1p(x.volume_ratio),
        body_atr=s*(x.close-x.open)/atr,ret5_atr=s*x.ret5/atr,
        trend_atr=s*(x.ema20-x.ema60)/atr,signed_flow=s*x.flow,signed_depth=s*x.depth,
        oi_change=x.oi_change,signed_basis=s*x.basis,signed_premium=s*x.premium,
        room_atr=room/atr,utc_sin=np.sin(2*np.pi*hour/24),utc_cos=np.cos(2*np.pi*hour/24),
        direction=s),index=x.index)
    return m.loc[:,FEATURE_NAMES].replace([np.inf,-np.inf],np.nan)

def labels(x,sig,fold,structure):
    """Independent hypothetical outcomes for every eligible V2 signal.
    Labels can overlap; performance replay separately enforces one position.
    Full 60-minute possible window must fit within fold and weekday."""
    rows=[]
    for p in plans(x,sig,fold,CFG,structure):
        t=replay_one(x,p,CFG)
        rows.append(dict(bar=p[0]-1,outcome=t["reason"],gross=t["side"]*(t["exit"]-t["entry"])))
    return pd.DataFrame(rows).set_index("bar") if rows else pd.DataFrame(columns=["outcome","gross"])

def fit_model(m,training):
    # Small sample: one regularized linear model, no extensive tuning.
    model=Pipeline([("impute",SimpleImputer(strategy="median")),
                    ("scale",StandardScaler()),
                    ("model",LogisticRegression(C=.2,max_iter=1000,random_state=17))])
    model.fit(m.iloc[training.index.to_numpy()],training.outcome)
    # Empirical payoff per outcome, calculated on training labels only.
    payoffs=training.groupby("outcome").gross.mean().to_dict()
    return model,payoffs

def score(model,payoffs,m,x,indices):
    probs=model.predict_proba(m.iloc[indices])
    classes=model.classes_
    expected=probs@np.array([payoffs[k] for k in classes])
    # Causal estimate of round-trip fee from completed close; realized
    # replay charges on actual entry and exit. No actual account fee implied.
    cost=2*COST*x.close.iloc[indices].to_numpy()/10000
    target=probs[:,list(classes).index("tp1")] if "tp1" in classes else np.zeros(len(indices))
    return pd.DataFrame(dict(p_target=target,expected_net=expected-cost),index=indices)

def filtered(sig,scores,threshold):
    out=np.zeros_like(sig)
    ids=scores.index[scores.expected_net>=threshold].to_numpy(dtype=int)
    out[ids]=sig[ids]
    return out

def calibration(y, scores, prior):
    actual=(y.outcome=="tp1").astype(int)
    p=scores.loc[y.index].p_target
    return dict(candidate_signals=len(y),observed_target_rate=round(float(actual.mean()),4),
        mean_predicted_target_probability=round(float(p.mean()),4),
        brier=round(float(brier_score_loss(actual,p)),4),
        constant_prior_brier=round(float(brier_score_loss(actual,np.full(len(y),prior))),4),
        auc=round(float(roc_auc_score(actual,p)),4) if actual.nunique()==2 else None)

def fold_result(x,sig,fold,structure):
    t=replay(x,sig,fold,CFG,structure)
    return t,{str(b):metrics(t,b) for b in (0,1,2,4)}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--data",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--tick-audit",action="store_true")
    a=p.parse_args(); a.out.mkdir(parents=True,exist_ok=True)
    x=features(a.data)
    if len(x)!=43200 or str(x.index[0].date())!="2026-11-01" or str(x.index[-1].date())!="2026-11-30":
        raise ValueError("requires November 2026 only")
    sig=make_signals(x)[RULE]; structure=market_structure(x); m=model_features(x,sig)
    early=labels(x,sig,"train_early",structure)
    check=labels(x,sig,"train_check",structure)
    train=labels(x,sig,"discovery",structure)
    val=labels(x,sig,"validation",structure)
    early_model,early_pay=fit_model(m,early)
    final_model,pay=fit_model(m,train)
    cscore=score(early_model,early_pay,m,x,check.index.to_numpy())
    vscore=score(final_model,pay,m,x,val.index.to_numpy())
    candidates=[]
    for threshold in THRESHOLDS:
        check_signal=filtered(sig,cscore,threshold); valid_signal=filtered(sig,vscore,threshold)
        d=metrics(replay(x,check_signal,"train_check",CFG,structure))
        v=metrics(replay(x,valid_signal,"validation",CFG,structure))
        candidates.append(dict(threshold=threshold,crossfit=d,validation=v))
    enough=[r for r in candidates if min(r[k]["trades"] for k in ("crossfit","validation"))>=20]
    eligible=[r for r in enough if r["threshold"]>=0 and min(r[k]["mean_net"] for k in ("crossfit","validation"))>0]
    if enough:
        winner=max(eligible or enough,key=lambda r:min(r[k]["mean_net"] for k in ("crossfit","validation")))
    else:
        # Best diagnostic threshold with any trades in both, no promotion.
        available=[r for r in candidates if min(r[k]["trades"] for k in ("crossfit","validation"))>0]
        if not available: raise RuntimeError("no scored trade in both development folds")
        winner=max(available,key=lambda r:min(r[k]["mean_net"] for k in ("crossfit","validation")))
    threshold=winner["threshold"]
    print("locked",winner,"eligible",len(eligible),flush=True)
    (a.out/"development_candidates.json").write_text(json.dumps(candidates,indent=2))
    # Model and threshold locked BEFORE comparison-period outcomes are generated.
    hold=labels(x,sig,"holdout",structure)
    hscore=score(final_model,pay,m,x,hold.index.to_numpy())
    hs=filtered(sig,hscore,threshold)
    hscore.assign(actual=hold.outcome,gross=hold.gross,selected=hscore.expected_net>=threshold,
                  signal_time=x.index[hscore.index]).to_csv(a.out/"holdout_predictions.csv",index_label="signal_bar")
    results={}
    for fold,ss in [("train_check",filtered(sig,cscore,threshold)),("validation",filtered(sig,vscore,threshold)),("holdout",hs)]:
        t,r=fold_result(x,ss,fold,structure); t.to_csv(a.out/f"{fold}_trades.csv",index=False); results[fold]=r
    _,base=fold_result(x,sig,"holdout",structure)
    # Prespecified zero-net threshold comparator, never used to reselect.
    strict_signal=filtered(sig,hscore,0.)
    strict_t,strict=fold_result(x,strict_signal,"holdout",structure)
    strict_t.to_csv(a.out/"holdout_strict_trades.csv",index=False)
    strict_audit={}
    audit={}
    if a.tick_audit:
        needed=set()
        for selected in (hs,strict_signal):
            for e,last,*_ in plans(x,selected,"holdout",CFG,structure): needed.update(range(e,last+1))
        if needed:
            print("full tick replay minutes",len(needed),flush=True)
            tape,meta=load_tape(a.data,x,needed)
            q=replay(x,hs,"holdout",CFG,structure,tape)
            q.to_csv(a.out/"holdout_tick_trades.csv",index=False)
            audit=dict(checks=meta,cost_sensitivity={str(b):metrics(q,b) for b in (0,1,2,4)})
            sq=replay(x,strict_signal,"holdout",CFG,structure,tape)
            sq.to_csv(a.out/"holdout_strict_tick_trades.csv",index=False)
            strict_audit={str(b):metrics(sq,b) for b in (0,1,2,4)}
    estimator=final_model.named_steps["model"]
    scaler=final_model.named_steps["scale"]
    parameters=dict(features=list(FEATURE_NAMES),classes=estimator.classes_.tolist(),
                    coefficients=estimator.coef_.tolist(),intercepts=estimator.intercept_.tolist(),
                    imputer_medians=final_model.named_steps["impute"].statistics_.tolist(),
                    scaler_mean=scaler.mean_.tolist(),scaler_scale=scaler.scale_.tolist(),training_payoffs=pay)
    (a.out/"model_parameters.json").write_text(json.dumps(parameters,indent=2))
    early_prior=float((early.outcome=="tp1").mean())
    prior=float((train.outcome=="tp1").mean())
    summary=dict(version="V4",entry=RULE,model="L2 logistic outcome probabilities C=0.2",features=list(FEATURE_NAMES),
                 train_candidate_labels=len(train),early_train_labels=len(early),training_outcomes=train.outcome.value_counts().to_dict(),
                 outcome_training_mean_gross=pay,threshold_candidates=len(candidates),eligible_count=len(eligible),selection=winner,
                 calibration={"crossfit":calibration(check,cscore,early_prior),"validation":calibration(val,vscore,prior),"holdout":calibration(hold,hscore,prior)},
                 results=results,holdout_baseline_ohlc=base,tick_audit=audit,strict_gate_ohlc=strict,strict_gate_tick=strict_audit,folds=FOLDS,promotion_allowed=False,
                 note="November retrospective; overlapping candidate labels are not independent. Threshold chosen without using current holdout outcomes, but period seen by prior versions. Fee assumption, no queue, latency, funding or market impact.")
    (a.out/"summary.json").write_text(json.dumps(summary,indent=2))
    print(json.dumps(summary,indent=2),flush=True)

if __name__=="__main__": main()
