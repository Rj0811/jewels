#!/usr/bin/env python3
"""Research-only XAUUSD sweep scalp replay. No orders are placed.

Rules: 1H EMA regime is context/direction; 15m alignment is recorded but not
required. A completed 5m 10-bar liquidity sweep is followed by a 1m close
through the prior five-bar structure, displacement and 3-candle FVG. Enter on
the next 1m open after a close-confirmed FVG rejection. Fixed 5/10 point exits,
sweep-extreme stop, 240-bar time stop. Stop-first on ambiguous OHLC bars.
"""
from __future__ import annotations
import csv, json, math, statistics, bisect
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "data" / "xauusd" / "tickerlayer"
OUT = Path("reports/xauusd_sweep_scalp_backtest.json")
SPREAD_POINTS = 0.63
TIME_STOP = 240
TFSEC = {"1m":60,"5m":300,"15m":900,"1h":3600}

def load(tf):
    found={}
    for p in sorted((ROOT/tf).glob("*.csv")):
        with p.open(newline="",encoding="utf-8") as f:
            for r in csv.DictReader(f):
                ts=int(datetime.fromisoformat(r["timestamp"].replace("Z","+00:00")).timestamp())
                x={"time":ts,**{k:float(r[k]) for k in ("open","high","low","close")}}
                found[ts]=x
    return [found[t] for t in sorted(found)]

def ema(xs,n):
    if len(xs)<n: return None
    a=2/(n+1); v=xs[0]
    for x in xs[1:]: v=a*x+(1-a)*v
    return v

def bias_at(hourly, now, hourly_times=None):
    if hourly_times is None: hourly_times=[x["time"] for x in hourly]
    rows=hourly[:bisect.bisect_right(hourly_times, now-3600)]
    if len(rows)<55:return "neutral"
    c=[x["close"] for x in rows[-60:]]
    e20,e50=ema(c,20),ema(c,50)
    if c[-1]>e20>e50:return "bullish"
    if c[-1]<e20<e50:return "bearish"
    return "neutral"

def atr(rows,n=14):
    if len(rows)<n+1:return 0.0
    tr=[]
    for i in range(1,len(rows)):
        b,p=rows[i],rows[i-1]
        tr.append(max(b["high"]-b["low"],abs(b["high"]-p["close"]),abs(b["low"]-p["close"])))
    return sum(tr[-n:])/n

def fvg_trigger(m1, confirm, direction, times):
    left=bisect.bisect_left(times, confirm)
    right=bisect.bisect_right(times, confirm+15*60-60)
    for idx in range(max(left,20),right):
        b=m1[idx]
        hist=m1[max(0,idx-20):idx]; prev=m1[max(0,idx-5):idx]
        avg=sum(abs(x["close"]-x["open"]) for x in hist)/len(hist)
        body=abs(b["close"]-b["open"]); atrv=atr(m1[max(0,idx-15):idx+1])
        if not avg or body<avg*1.15 or body<atrv*0.4:continue
        if direction=="bearish":
            lo,hi=b["high"],m1[idx-2]["low"]
            valid=b["close"]<b["open"] and b["close"]<min(x["low"] for x in prev)
        else:
            lo,hi=m1[idx-2]["high"],b["low"]
            valid=b["close"]>b["open"] and b["close"]>max(x["high"] for x in prev)
        if valid and hi>lo and hi-lo>=0.03*atr(m1[max(0,idx-15):idx+1]):
            return {"time":b["time"],"low":lo,"high":hi,"mid":(lo+hi)/2,
              "body_ratio":body/avg,"body_atr":body/max(atrv,1e-9),
              "fvg_atr":(hi-lo)/max(atrv,1e-9)}
    return None



def find_setups(bars):
    m1,m5,m15,h1=(bars[k] for k in ("1m","5m","15m","1h"))
    setups=[]; used_until=0; m1_times=[x["time"] for x in m1]; h1_times=[x["time"] for x in h1]
    for i,b in enumerate(m5):
        confirm=b["time"]+300
        if confirm<=used_until or i<10:continue
        direction=bias_at(h1,confirm,h1_times)
        if direction=="neutral":continue
        prev=m5[i-10:i]
        if direction=="bearish":
            level=max(x["high"] for x in prev); swept=b["high"]>level and b["close"]<level; extreme=b["high"]
        else:
            level=min(x["low"] for x in prev); swept=b["low"]<level and b["close"]>level; extreme=b["low"]
        if not swept:continue
        trig=fvg_trigger(m1,confirm,direction,m1_times)
        if not trig:continue
        retest=None
        left=bisect.bisect_right(m1_times,trig["time"])
        right=bisect.bisect_right(m1_times,confirm+8*300-60)
        for c in m1[left:right]:
            if c["low"]>trig["high"] or c["high"]<trig["low"]:continue
            rng=max(c["high"]-c["low"],1e-9); loc=(c["close"]-c["low"])/rng
            if direction=="bearish":
                reject=c["close"]<c["open"] and c["close"]<=trig["mid"] and loc<=0.55
            else:
                reject=c["close"]>c["open"] and c["close"]>=trig["mid"] and loc>=0.45
            if reject:retest=c;break
        if retest is None:continue
        nxt_idx=bisect.bisect_left(m1_times,retest["time"]+60)
        if nxt_idx>=len(m1) or m1[nxt_idx]["time"]!=retest["time"]+60:continue
        p15=[x for x in m15 if x["time"]+900<=confirm]
        p15_bias="neutral"
        if len(p15)>=25:
            cs=[x["close"] for x in p15[-40:]]; e=ema(cs,20)
            p15_bias="bullish" if cs[-1]>e else "bearish" if cs[-1]<e else "neutral"
        buffer=max(0.15*atr([x for x in m5 if x["time"]+300<=confirm][-15:]),0.25)
        stop=extreme+buffer if direction=="bearish" else extreme-buffer
        entry=m1[nxt_idx]["open"]
        if (direction=="bearish" and stop<=entry) or (direction=="bullish" and stop>=entry):continue
        setups.append({"direction":direction,"sweep_time":confirm-300,"sweep_level":level,
          "sweep_extreme":extreme,"trigger_time":trig["time"],"fvg_low":trig["low"],
          "fvg_high":trig["high"],"displacement_body_ratio":trig["body_ratio"],
          "displacement_atr":trig["body_atr"],"fvg_atr":trig["fvg_atr"],
          "retest_time":retest["time"],"entry_time":m1[nxt_idx]["time"],
          "entry":entry,"stop":stop,"stop_distance":abs(stop-entry),"bias_15m":p15_bias,
          "counter_15m":p15_bias not in (direction,"neutral")})
        used_until=m1[nxt_idx]["time"]+TIME_STOP*60
    return setups

def evaluate(setups,m1,target,spread):
    results=[]; next_free=0; m1_times=[x["time"] for x in m1]
    for s in setups:
        if s["entry_time"]<next_free:continue
        long=s["direction"]=="bullish"; entry=s["entry"]; stop=s["stop"]
        tp=entry+target if long else entry-target
        outcome=None; exit_price=None; exit_time=None
        start_idx=bisect.bisect_left(m1_times,s["entry_time"])
        path=m1[start_idx:start_idx+TIME_STOP]
        for b in path:
            sh=b["low"]<=stop if long else b["high"]>=stop
            th=b["high"]>=tp if long else b["low"]<=tp
            if sh:outcome="STOP";exit_price=stop;exit_time=b["time"];break
            if th:outcome="TARGET";exit_price=tp;exit_time=b["time"];break
        if outcome is None and path:
            b=path[-1];exit_price=b["close"];exit_time=b["time"];outcome="TIME_EXIT"
        if outcome is None:continue
        gross=exit_price-entry if long else entry-exit_price; net=gross-spread
        results.append({**s,"target_points":target,"exit_time":exit_time,"exit_reason":outcome,
          "exit_price":exit_price,"gross_points":round(gross,3),"net_points":round(net,3),
          "spread_assumption_points":spread,"r_net":round(net/s["stop_distance"],4)})
        next_free=exit_time+60
    return results

def metrics(ts,days):
    rs=[x["r_net"] for x in ts]; gp=sum(max(0,x["net_points"]) for x in ts); gl=-sum(min(0,x["net_points"]) for x in ts)
    eq=peak=dd=0.0
    for r in rs:eq+=r;peak=max(peak,eq);dd=max(dd,peak-eq)
    return {"trades":len(ts),"wins":sum(r>0 for r in rs),"losses":sum(r<=0 for r in rs),
      "win_rate_pct":round(100*sum(r>0 for r in rs)/len(rs),2) if rs else 0,
      "profit_factor":round(gp/gl,3) if gl else (999 if gp else 0),
      "net_points":round(sum(x["net_points"] for x in ts),3),"net_r":round(sum(rs),3),
      "expectancy_r":round(statistics.mean(rs),4) if rs else 0,"max_drawdown_r":round(dd,3),
      "trades_per_day":round(len(ts)/max(days,1),3),
      "counter_15m_trades":sum(x["counter_15m"] for x in ts)}

def main():
    bars={tf:load(tf) for tf in TFSEC}
    if any(not bars[x] for x in bars):raise SystemExit("Missing timeframe CSV data")
    setups=find_setups(bars); m1=bars["1m"]
    start,end=m1[0]["time"],m1[-1]["time"]; split=m1[int(len(m1)*0.7)]["time"]
    days=max(1,(end-start)//86400+1); devdays=max(1,(split-start)//86400+1); testdays=max(1,(end-split)//86400+1)
    quote_file=ROOT.parent/"forward_validation"/"quotes_2026-11.csv"
    quote_spreads=[]
    if quote_file.exists():
        with quote_file.open(newline="",encoding="utf-8") as qf:
            quote_spreads=[float(r["spread_points"]) for r in csv.DictReader(qf) if r.get("spread_points")]
    observed_median=statistics.median(quote_spreads) if quote_spreads else None
    costs=sorted(set([0,SPREAD_POINTS]+([round(observed_median,4)] if observed_median is not None else [])))
    report={"strategy":"Sweep Scalp experimental; 1H context, 15m soft filter, 5m sweep, 1m MSS/displacement/FVG/retest",
      "window_utc":[datetime.fromtimestamp(start,timezone.utc).isoformat(),datetime.fromtimestamp(end,timezone.utc).isoformat()],
      "split_70_30_utc":datetime.fromtimestamp(split,timezone.utc).isoformat(),
      "bar_counts":{k:len(v) for k,v in bars.items()},"candidate_setups":len(setups),
      "counter_15m_candidates":sum(x["counter_15m"] for x in setups),
      "assumptions":{"fixed_targets_points":[5,10],"spread_sensitivity_points":costs,
        "quote_observations":len(quote_spreads),"observed_quote_spread_median_points":observed_median,
        "stop":"beyond sweep extreme by max(0.15*ATR5, 0.25 points)","execution":"next 1m open after completed retest candle",
        "ambiguous_bar":"stop-first","time_stop_minutes":TIME_STOP,
        "cost_note":"0.63 points is a sensitivity assumption from the observed quote, not historical spread data."},
      "results":{},"filter_results":{},"setups":setups}
    filters={
      "baseline": lambda x: True,
      "15m_aligned": lambda x: not x["counter_15m"] and x["bias_15m"]!="neutral",
      "strong_displacement": lambda x: x["displacement_body_ratio"]>=1.5 and x["displacement_atr"]>=0.55,
      "larger_fvg": lambda x: x["fvg_atr"]>=0.10,
      "aligned_plus_strong": lambda x: not x["counter_15m"] and x["bias_15m"]!="neutral" and x["displacement_body_ratio"]>=1.5 and x["displacement_atr"]>=0.55,
      "aligned_strong_large_fvg": lambda x: not x["counter_15m"] and x["bias_15m"]!="neutral" and x["displacement_body_ratio"]>=1.5 and x["displacement_atr"]>=0.55 and x["fvg_atr"]>=0.10,
    }
    for target in (5,10):
      for cost in costs:
        ts=evaluate(setups,m1,target,cost)
        dev=[x for x in ts if x["entry_time"]<split]; test=[x for x in ts if x["entry_time"]>=split]
        report["results"][f"target_{target}_spread_{cost}"]={"development_70pct":metrics(dev,devdays),
          "out_of_sample_30pct":metrics(test,testdays),"combined":metrics(ts,days),"trade_log":ts}
        for fname,fn in filters.items():
          chosen=[x for x in setups if fn(x)]
          fts=evaluate(chosen,m1,target,cost)
          fd=[x for x in fts if x["entry_time"]<split]; fo=[x for x in fts if x["entry_time"]>=split]
          report["filter_results"][f"{fname}_target_{target}_spread_{cost}"]={
            "development_70pct":metrics(fd,devdays),"out_of_sample_30pct":metrics(fo,testdays),
            "combined":metrics(fts,days),"candidate_setups":len(chosen)}
    forward_start=int(datetime(2026,11,16,tzinfo=timezone.utc).timestamp())
    forward_setups=[x for x in setups if x["entry_time"]>=forward_start]
    forward_end=m1[-1]["time"]
    forward_days=max(1,(forward_end-forward_start)//86400+1)
    report["forward_validation"]={"start_utc":"2026-11-16T00:00:00+00:00",
      "last_bar_utc":datetime.fromtimestamp(forward_end,timezone.utc).isoformat(),
      "candidate_setups":len(forward_setups),"quote_observations":len(quote_spreads),
      "observed_quote_spread_median_points":observed_median,"results":{}}
    for target in (5,10):
      for cost in (0,SPREAD_POINTS):
        for fname,fn in filters.items():
          chosen=[x for x in forward_setups if fn(x)]
          fts=evaluate(chosen,m1,target,cost)
          report["forward_validation"]["results"][f"{fname}_target_{target}_spread_{cost}"]=metrics(fts,forward_days)
    OUT.parent.mkdir(exist_ok=True);OUT.write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
    summary={k:v for k,v in report.items() if k not in ("setups",)}
    for v in summary["results"].values():v.pop("trade_log",None)
    print(json.dumps(summary,indent=2))

if __name__=="__main__":main()
