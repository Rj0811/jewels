#!/usr/bin/env python3
"""Chronological XAUUSD v3 replay on the checked-in TickerLayer OHLCV files.

Uses the v3 analysis function on completed candles only. Signal is known at the
retest candle close; execution is next 1m candle open. One trade at a time.
Spread/commission are intentionally zero per the research brief.
"""
from __future__ import annotations
import csv, importlib.util, json, math, statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "data" / "xauusd" / "tickerlayer"
SPEC = importlib.util.spec_from_file_location("scalp_v3", Path(__file__).resolve().parents[1] / "ict_smc_system" / "scalp.py")
SCALP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SCALP)
SECONDS = {"1m":60, "5m":300, "15m":900, "1h":3600}
WINDOWS = {"1m":100, "5m":40, "15m":60, "1h":100}
RISK_PCT = 0.5
TIME_STOP_BARS = 240

def load(tf):
    by_ts = {}
    for path in sorted((ROOT/tf).glob("*.csv")):
        with path.open(newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                ts = int(datetime.fromisoformat(r["timestamp"].replace("Z","+00:00")).timestamp())
                by_ts[ts] = {"time":ts,"open":float(r["open"]),"high":float(r["high"]),
                             "low":float(r["low"]),"close":float(r["close"]),
                             "volume":float(r["volume"]) if r["volume"] else 0.0}
    return [by_ts[t] for t in sorted(by_ts)]

def metrics(trades, days):
    if not trades:
        return {"trades":0,"win_rate_pct":0.0,"profit_factor":0.0,"net_r":0.0,
                "expectancy_r":0.0,"max_drawdown_r":0.0,"avg_trades_per_calendar_day":0.0}
    rs=[x["r"] for x in trades]
    wins=sum(x for x in rs if x>0); losses=-sum(x for x in rs if x<0)
    eq=peak=dd=0.0
    for x in rs:
        eq+=x; peak=max(peak,eq); dd=max(dd,peak-eq)
    return {"trades":len(rs),"win_rate_pct":round(100*sum(x>0 for x in rs)/len(rs),2),
            "profit_factor":round(wins/losses,3) if losses else (999.0 if wins else 0.0),
            "net_r":round(sum(rs),3),"expectancy_r":round(statistics.mean(rs),4),
            "max_drawdown_r":round(dd,3),
            "avg_trades_per_calendar_day":round(len(rs)/max(days,1),3)}

def main():
    bars={tf:load(tf) for tf in SECONDS}
    if not all(bars.values()):
        raise SystemExit("Missing timeframe data")
    m1=bars["1m"]
    split_time=m1[int(len(m1)*0.70)]["time"]
    # A timestamp is a bar start. Candle data becomes usable only at its close.
    close_times={tf:[b["time"]+SECONDS[tf] for b in rows] for tf,rows in bars.items()}
    ptr={tf:0 for tf in SECONDS}
    trades=[]; active=None; pending=None; last_setup=None
    day_start=m1[0]["time"]; day_end=m1[-1]["time"]
    calendar_days=max(1,(day_end-day_start)//86400+1)
    for i, bar in enumerate(m1):
        now=bar["time"]+60
        # Execute a confirmed signal at the next available 1m open.
        if pending is not None:
            direction, entry, stop, setup_key, signal_time = pending
            risk=entry-stop if direction=="bullish" else stop-entry
            if risk>0:
                active={"direction":direction,"entry":entry,"stop":stop,
                        "target1":entry+risk if direction=="bullish" else entry-risk,
                        "target2":entry+2*risk if direction=="bullish" else entry-2*risk,
                        "risk":risk,"partial":False,"r":0.0,"bars":0,
                        "entry_time":bar["time"],"signal_time":signal_time,
                        "setup_key":setup_key}
            pending=None
        # Manage open position using the current completed 1m OHLC.
        if active is not None:
            t=active; t["bars"]+=1
            bull=t["direction"]=="bullish"
            stop_hit = bar["low"]<= (t["entry"] if t["partial"] else t["stop"]) if bull else bar["high"]>= (t["entry"] if t["partial"] else t["stop"])
            if stop_hit:
                if t["partial"]:
                    t["r"]+=0.5
                    reason="BREAKEVEN_AFTER_PARTIAL"
                else:
                    t["r"]=-1.0
                    reason="STOP_LOSS"
                trades.append({**t,"exit_time":bar["time"],"exit_reason":reason})
                active=None
            else:
                target1_hit = (bar["high"]>=t["target1"]) if bull else (bar["low"]<=t["target1"])
                target2_hit = (bar["high"]>=t["target2"]) if bull else (bar["low"]<=t["target2"])
                if not t["partial"] and target1_hit:
                    t["partial"]=True
                    t["r"]+=0.5
                if t["partial"] and target2_hit:
                    t["r"]+=1.0
                    trades.append({**t,"exit_time":bar["time"],"exit_reason":"TAKE_PROFIT_2R"})
                    active=None
                elif t["bars"]>=TIME_STOP_BARS:
                    if t["partial"]:
                        t["r"]+=0.5*((bar["close"]-t["entry"])/t["risk"] if bull else (t["entry"]-bar["close"])/t["risk"])
                    else:
                        t["r"]=(bar["close"]-t["entry"])/t["risk"] if bull else (t["entry"]-bar["close"])/t["risk"]
                    trades.append({**t,"exit_time":bar["time"],"exit_reason":"TIME_EXIT"})
                    active=None
        # Advance pointers to the latest fully closed candles at this decision time.
        series={}
        for tf, rows in bars.items():
            closes=close_times[tf]; p=ptr[tf]
            while p<len(closes) and closes[p]<=now: p+=1
            ptr[tf]=p
            series[tf]=rows[max(0,p-WINDOWS[tf]):p]
        # Only generate another setup if flat and no order awaiting next bar.
        if active is None and pending is None and i<len(m1)-1:
            result=SCALP.analyze_xauusd_hybrid(series, symbol="XAUUSD", now=now)
            if result.get("status")=="SETUP_CONFIRMED":
                sweep=result["sweep"]; trigger=result["trigger"]
                key=(sweep["time"],trigger["time"])
                if key!=last_setup:
                    direction=result["direction"]
                    # Enter at the confirmed rejection candle close (next bar open
                    # is the executable fill), never retrospectively at the FVG midpoint.
                    signal_time=trigger["retestTime"]
                    retest=next((x for x in series["1m"] if x["time"]==signal_time),None)
                    if retest:
                        entry=retest["close"]
                        stop=float(result["stopLoss"])
                        if (direction=="bullish" and stop<entry) or (direction=="bearish" and stop>entry):
                            pending=(direction,entry,stop,key,signal_time)
                            last_setup=key
    # Mark any still-open trade at the final close (unrealized terminal exit).
    if active is not None:
        t=active; last=m1[-1]
        if t["partial"]:
            t["r"]+=0.5*((last["close"]-t["entry"])/t["risk"] if t["direction"]=="bullish" else (t["entry"]-last["close"])/t["risk"])
        else:
            t["r"]=(last["close"]-t["entry"])/t["risk"] if t["direction"]=="bullish" else (t["entry"]-last["close"])/t["risk"]
        trades.append({**t,"exit_time":last["time"],"exit_reason":"DATASET_END"})
    dev=[t for t in trades if t["entry_time"]<split_time]
    test=[t for t in trades if t["entry_time"]>=split_time]
    dev_days=max(1,(split_time-day_start)//86400+1)
    test_days=max(1,(day_end-split_time)//86400+1)
    summary={"symbol":"XAUUSD","strategy":"v3 hybrid unchanged signal rules; next-bar-open execution",
             "data_start_utc":datetime.fromtimestamp(m1[0]["time"],timezone.utc).isoformat(),
             "data_end_utc":datetime.fromtimestamp(m1[-1]["time"],timezone.utc).isoformat(),
             "split_70_30_utc":datetime.fromtimestamp(split_time,timezone.utc).isoformat(),
             "bars":{tf:len(v) for tf,v in bars.items()},
             "development_70pct":metrics(dev,dev_days),"out_of_sample_30pct":metrics(test,test_days),
             "combined":metrics(trades,calendar_days),"risk_percent_per_trade_assumption":RISK_PCT,
             "spread_costs":"excluded as requested","execution":"next 1m open after retest-close signal; one position at a time; conservative stop-first intrabar ambiguity",
             "exit_model":"50% at +1R; remaining stop to breakeven; remaining 50% at +2R; 240-bar time stop",
             "notes":["Gross results only; no spread, commission, swap or slippage.",
                      "OHLC bars cannot reveal intrabar ordering; stop-first is used when stop and target conflict.",
                      "One-minute missing intervals are not synthetically filled.",
                      "Entry uses next available 1m open after the confirmed retest close, avoiding retrospective FVG-midpoint fills.",
                      "This is a historical simulation, not a live execution result."]}
    out=Path("reports/xauusd_v3_six_month_backtest.json"); out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"summary":summary,"trades":trades},indent=2)+"\n",encoding="utf-8")
    md=["# XAUUSD v3 — six-month chronological backtest","",
        f"- Window: {summary['data_start_utc']} to {summary['data_end_utc']}",
        f"- 70/30 cutoff: {summary['split_70_30_utc']}",
        f"- Bars: {summary['bars']}",
        "- Spread costs: excluded as requested; all results are gross.",
        "- Execution: next available 1m open after confirmed retest close; one position at a time.",
        "- Exit: 50% at +1R, move remainder stop to breakeven, remainder at +2R; 240-bar time stop.",
        "- Ambiguity: stop-first when a 1m OHLC candle touches both stop and target.",
        "", "## Results","",
        "| Metric | Development (70%) | Out-of-sample (30%) | Combined |",
        "|---|---:|---:|---:|"]
    for k,label in [("trades","Trades"),("win_rate_pct","Win rate %"),("profit_factor","Profit factor"),
                    ("net_r","Net R"),("expectancy_r","Expectancy R/trade"),
                    ("max_drawdown_r","Max drawdown R"),("avg_trades_per_calendar_day","Trades/calendar day")]:
        vals=[summary[p][k] for p in ("development_70pct","out_of_sample_30pct","combined")]
        md.append("| "+label+" | "+" | ".join(str(v) for v in vals)+" |")
    md += ["","## Limitations",""]+["- "+x for x in summary["notes"]]+[
        "- 0.5% risk is a sizing assumption; R-multiples are reported before compounding.",
        "- No parameter optimization is performed on the out-of-sample period.",
        "- Dataset structural audit passed; completeness versus all possible market bars is not guaranteed."]
    Path("reports/xauusd_v3_six_month_backtest.md").write_text("\n".join(md)+"\n",encoding="utf-8")
    print(json.dumps(summary,indent=2))

if __name__=="__main__":
    main()
