"""Delta XAUTUSD fee convention for frozen November JEWEL research outcomes.

Reprice prior aggregate results; not a new market replay or execution simulation.
Fees on weighted entry + exit notional (per unit); funding/slippage separate.
"""
import argparse, json
from pathlib import Path

BASE_FEE_BPS=1.0
GST_RATE=.18
FEE_BPS=BASE_FEE_BPS*(1+GST_RATE)
STRESS_BPS=(1.5,2.0)

def fee_points(entry,exit_price,bps=FEE_BPS):
    if min(entry,exit_price,bps)<0:raise ValueError("negative price or fee")
    return (entry+exit_price)*bps/10000

def reprice(gross, old_net, trades, old_bps=2.0):
    if old_bps<=0 or trades<0:raise ValueError("invalid original cost or trade count")
    fee=gross-old_net
    if fee<-.002:raise ValueError("net exceeds gross")
    fee=max(0.,fee)
    return dict(trades=trades,gross_points=round(gross,3),old_net_points=round(old_net,3),
        delta_net_points=round(gross-fee*FEE_BPS/old_bps,3),
        stress_1_5_bps_net_points=round(gross-fee*1.5/old_bps,3),
        delta_mean_net=round((gross-fee*FEE_BPS/old_bps)/trades,4) if trades else None)

def curve(c):
    if c["0"]["trades"]!=c["2"]["trades"]:raise ValueError("cost changed trade schedule")
    return reprice(c["0"]["net_points"],c["2"]["net_points"],c["2"]["trades"])

def snapshot(m):return reprice(m["gross_points"],m["net_points"],m["trades"])

def build(root):
    j={n:json.loads((root/n/'results/summary.json').read_text()) for n in
        ("v2","v3","v4","exit_analysis","regime_router","v2_loss_review","retest_entry","quality_review","missed_opportunities")}
    rows=[]
    def add(name,source,fold,c,raw,mode="curve"):
        result=curve(c) if mode=="curve" else snapshot(c)
        rows.append(dict(strategy=name,source=source,period=fold,execution="raw" if raw else "OHLC",**result))
    for v in ('v2','v3','v4'):
        for f,c in j[v]['results'].items():
            if f!="holdout" and v!="v2":add(v,v,f,c,False)
        add(v,v,"holdout",j[v]['tick_audit']['cost_sensitivity'],True)
    add("v4_strict","v4","holdout",j["v4"]["strict_gate_tick"],True)
    for f,styles in j["exit_analysis"]["results"].items():
        for name,c in styles.items():
            if name=="full_1r" and f=="holdout":continue
            add("v2" if name=="full_1r" else name,"exit_analysis",f,c,True)
    for n,x in j["regime_router"]["tick_audit"].items():
        if n in ("selected","structural"):add("router_"+n,"regime_router","holdout",x,True)
    for n,x in j["v2_loss_review"]["tick_audit"].items():
        if n!="checks":add(n,"v2_loss_review","holdout",x,True)
    for n,x in j["retest_entry"]["comparison"].items():
        for f,z in x.items():
            if f!="holdout":add(n,"retest_entry",f,z["costs"],False)
        add(n,"retest_entry","holdout",j["retest_entry"]["tick_audit"][n]["costs"],True)
    for n,x in j["quality_review"]["comparison"].items():
        if n=="all_tp5":continue
        for f,z in x.items():add(n,"quality_review",f,z["costs"],True)
    for n,x in j["missed_opportunities"]["v2_plus_catalog_schedules"].items():
        for f,z in x.items():add(n,"missed_opportunities",f,z,False,"snapshot")
    return dict(fee_bps_per_side=FEE_BPS,base_fee_bps=BASE_FEE_BPS,gst_rate=GST_RATE,round_trip_bps=2*FEE_BPS,
        stress_bps_per_side=STRESS_BPS,rows=rows,promotion_allowed=False,
        limitations=["All inputs are frozen historical November 2026 XAUUSDT summaries, rounded totals; net points approximate.",
          "Same trades and historical exit/CTC decisions at original 2 bps; no selection, entry, margin or CTC recalculation.",
          "Only fee accounting changes; do not interpolate win rate, profit factor or drawdown. Funding, spread, slippage excluded.",
          "Raw and OHLC labeled separately; V4 train_check not full discovery. No independent month, no Delta execution data."])

def main():
    p=argparse.ArgumentParser();p.add_argument("--root",type=Path,default=Path(__file__).resolve().parent.parent);p.add_argument("--out",type=Path,required=True);a=p.parse_args()
    result=build(a.root);a.out.mkdir(parents=True,exist_ok=True)
    (a.out/"summary.json").write_text(json.dumps(result,indent=2))
    print("rows",len(result['rows']))
    for r in result["rows"]:
        if r["period"]=="holdout":print(r["strategy"],r["execution"],r["trades"],r["delta_net_points"],r["delta_mean_net"])
if __name__=="__main__":main()
