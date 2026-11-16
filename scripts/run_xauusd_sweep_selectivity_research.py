#!/usr/bin/env python3
"""Small, predeclared filter comparison; development ranks, OOS is held out."""
import json
from datetime import datetime, timezone
import run_xauusd_sweep_scalp_backtest as base

CONFIGS = [
    {"name":"baseline","displacement_mult":1.15,"atr_mult":0.4,"fvg_atr_min":0.03,"require_15m_alignment":False,"min_sweep_atr":0.0},
    {"name":"stronger_displacement","displacement_mult":1.35,"atr_mult":0.5,"fvg_atr_min":0.03,"require_15m_alignment":False,"min_sweep_atr":0.0},
    {"name":"15m_aligned","displacement_mult":1.15,"atr_mult":0.4,"fvg_atr_min":0.03,"require_15m_alignment":True,"min_sweep_atr":0.0},
    {"name":"deeper_sweep","displacement_mult":1.15,"atr_mult":0.4,"fvg_atr_min":0.03,"require_15m_alignment":False,"min_sweep_atr":0.15},
    {"name":"combined_strict","displacement_mult":1.35,"atr_mult":0.5,"fvg_atr_min":0.05,"require_15m_alignment":True,"min_sweep_atr":0.15},
]

def main():
    bars={tf:base.load(tf) for tf in base.TFSEC}
    m1=bars["1m"]; start,end=m1[0]["time"],m1[-1]["time"]
    split=m1[int(len(m1)*0.7)]["time"]
    days=max(1,(end-start)//86400+1); devdays=max(1,(split-start)//86400+1); testdays=max(1,(end-split)//86400+1)
    output={"window_utc":[datetime.fromtimestamp(start,timezone.utc).isoformat(),datetime.fromtimestamp(end,timezone.utc).isoformat()],
      "split_utc":datetime.fromtimestamp(split,timezone.utc).isoformat(),
      "method":"Five predeclared configurations. Rank only on development net expectancy at 0.63-point cost; report untouched chronological OOS separately. Not a parameter optimizer.",
      "configurations":[]}
    for cfg in CONFIGS:
        setups=base.find_setups(bars,**{k:v for k,v in cfg.items() if k!="name"})
        item={"name":cfg["name"],"parameters":cfg,"candidate_setups":len(setups),"counter_15m":sum(x["counter_15m"] for x in setups),"targets":{}}
        for target in (5,10):
            for cost in (0.0,base.SPREAD_POINTS):
                trades=base.evaluate(setups,m1,target,cost)
                dev=[x for x in trades if x["entry_time"]<split]
                oos=[x for x in trades if x["entry_time"]>=split]
                item["targets"][f"{target}pt_cost_{cost}"]={"development":base.metrics(dev,devdays),"out_of_sample":base.metrics(oos,testdays),"combined":base.metrics(trades,days)}
        output["configurations"].append(item)
    # Rank on development only; ties prefer fewer trades to avoid rewarding raw frequency.
    ranked=sorted(output["configurations"],key=lambda x:(x["targets"]["5pt_cost_0.63"]["development"]["expectancy_r"],-x["targets"]["5pt_cost_0.63"]["development"]["trades"]),reverse=True)
    output["development_ranking_5pt_after_costs"]=[{"name":x["name"],"development":x["targets"]["5pt_cost_0.63"]["development"],"oos":x["targets"]["5pt_cost_0.63"]["out_of_sample"]} for x in ranked]
    out=base.OUT.parent/"xauusd_sweep_selectivity_research.json"
    out.parent.mkdir(exist_ok=True);out.write_text(json.dumps(output,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(output,indent=2))

if __name__=="__main__":main()
