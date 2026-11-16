#!/usr/bin/env python3
"""Research-only selective XAUUSD sweep scalp replay. No orders are placed.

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
OUT = Path("reports/xauusd_sweep_scalp_selective_backtest.json")
SPREAD_POINTS = 0.63
TIME_STOP = 240
MIN_SWEEP_ATR = 0.05
MIN_SWEEP_POINTS = 0.15
MIN_BODY_AVG = 1.50
MIN_BODY_ATR = 0.55
MIN_FVG_ATR = 0.05
RETEST_WINDOW_MINUTES = 20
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
        body=abs(b["close"]-b["open"])
        if not avg or body<avg*MIN_BODY_AVG or body<atr(m1[max(0,idx-15):idx+1])*MIN_BODY_ATR:continue
        if direction=="bearish":
            lo,hi=b["high"],m1[idx-2]["low"]
            valid=b["close"]<b["open"] and b["close"]<min(x["low"] for x in prev)
        else:
            lo,hi=m1[idx-2]["high"],b["low"]
            valid=b["close"]>b["open"] and b["close"]>max(x["high"] for x in prev)
        if valid and hi>lo and hi-lo>=MIN_FVG_ATR*atr(m1[max(0,idx-15):idx+1]):
            return {"time":b["time"],"low":lo,"high":hi,"mid":(lo+hi)/2}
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
            close_loc=(b["close"]-b["low"])/max(b["high"]-b["low"],1e-9)
            penetration=b["high"]-level
            rejected_close=close_loc<=0.40
        else:
            level=min(x["low"] for x in prev); swept=b["low"]<level and b["close"]>level; extreme=b["low"]
            close_loc=(b["close"]-b["low"])/max(b["high"]-b["low"],1e-9)
            penetration=level-b["low"]
            rejected_close=close_loc>=0.60
        if not swept or not rejected_close:continue
        sweep_atr=atr(m5[max(0,i-14):i+1])
        if penetration<max(MIN_SWEEP_ATR*sweep_atr,MIN_SWEEP_POINTS):continue
        # Require 15m EMA alignment with the 1h regime.
        p15=[x for x in m15 if x["time"]+900<=confirm]
        if len(p15)<25:continue
        cs=[x["close"] for x in p15[-40:]]; e=ema(cs,20)
        p15_bias="bullish" if cs[-1]>e else "bearish" if cs[-1]<e else "neutral"
        if p15_bias!=direction:continue
        trig=fvg_trigger(m1,confirm,direction,m1_times)
        if not trig:continue
        retest=None
        left=bisect.bisect_right(m1_times,trig["time"])
        right=bisect.bisect_right(m1_times,confirm+RETEST_WINDOW_MINUTES*60-60)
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
        buffer=max(0.15*atr([x for x in m5 if x["time"]+300<=confirm][-15:]),0.25)
        stop=extreme+buffer if direction=="bearish" else extreme-buffer
        entry=m1[nxt_idx]["open"]
        if (direction=="bearish" and stop<=entry) or (direction=="bullish" and stop>=entry):continue
        setups.append({"direction":direction,"sweep_time":confirm-300,"sweep_level":level,
          "sweep_extreme":extreme,"trigger_time":trig["time"],"fvg_low":trig["low"],
          "fvg_high":trig["high"],"retest_time":retest["time"],"entry_time":m1[nxt_idx]["time"],
          "entry":entry,"stop":stop,"stop_distance":abs(stop-entry),"bias_15m":p15_bias,
          "counter_15m":p15_bias not in (direction,"neutral")})
        used_until=m1[nxt_idx]["time"]+TIME_STOP*60
    return setups

def evaluate(setups,m1,target,spread):
    results=[]; next_free=0
    for s in setups:
        if s["entry_time"]<next_free:continue
        long=s["direction"]=="bullish"; entry=s["entry"]; stop=s["stop"]
        tp=entry+target if long else entry-target
        outcome=None; exit_price=None; exit_time=None
        path=[x for x in m1 if x["time"]>=s["entry_time"]][:TIME_STOP]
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
    report={"strategy":"Selective Sweep Scalp; 1H regime + hard 15m alignment + rejection-quality 5m sweep + stricter 1m confirmation",
      "window_utc":[datetime.fromtimestamp(start,timezone.utc).isoformat(),datetime.fromtimestamp(end,timezone.utc).isoformat()],
      "split_70_30_utc":datetime.fromtimestamp(split,timezone.utc).isoformat(),
      "bar_counts":{k:len(v) for k,v in bars.items()},"candidate_setups":len(setups),
      "counter_15m_candidates":sum(x["counter_15m"] for x in setups),
      "assumptions":{"fixed_targets_points":[5,10],"spread_sensitivity_points":[0,SPREAD_POINTS],
        "stop":"beyond sweep extreme by max(0.15*ATR5, 0.25 points)","execution":"next 1m open after completed retest candle","filters":{"15m":"must align with 1h direction","sweep":"penetration >= max(0.05*ATR5, 0.15 points); close in outer 40% rejection zone","1m_displacement":"body >= 1.50x prior 20-bar mean and >= 0.55 ATR","minimum_fvg":"0.05 ATR","retest_window_minutes":RETEST_WINDOW_MINUTES},
        "ambiguous_bar":"stop-first","time_stop_minutes":TIME_STOP,
        "cost_note":"0.63 points is a sensitivity assumption from the observed quote, not historical spread data."},
      "results":{},"setups":setups}
    for target in (5,10):
      for cost in (0,SPREAD_POINTS):
        ts=evaluate(setups,m1,target,cost)
        dev=[x for x in ts if x["entry_time"]<split]; test=[x for x in ts if x["entry_time"]>=split]
        report["results"][f"target_{target}_spread_{cost}"]={"development_70pct":metrics(dev,devdays),
          "out_of_sample_30pct":metrics(test,testdays),"combined":metrics(ts,days),"trade_log":ts}
    OUT.parent.mkdir(exist_ok=True);OUT.write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
    summary={k:v for k,v in report.items() if k not in ("setups",)}
    for v in summary["results"].values():v.pop("trade_log",None)
    print(json.dumps(summary,indent=2))

if __name__=="__main__":main()
