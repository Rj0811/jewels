"""Descriptive OHLC outcomes; censored paths excluded from realized-like metrics."""
from collections import Counter,defaultdict
from datetime import datetime,timezone
from statistics import mean
import math

def session(t):
    hour=datetime.fromtimestamp(t,timezone.utc).hour
    return "00-08 UTC" if hour<8 else "08-13 UTC" if hour<13 else "13-21 UTC" if hour<21 else "21-24 UTC"

def summarize(trades):
    complete=[r for r in trades if r["status"]=="complete"]
    pnl=[r["net_points"] for r in complete];rs=[r["net_r"] for r in complete]
    n=len(complete);wins=sum(x>0 for x in pnl);losses=sum(x<0 for x in pnl)
    gross_gain=math.fsum(x for x in pnl if x>0);gross_loss=-math.fsum(x for x in pnl if x<0)
    running=peak=dd=0.;streak=longest=0
    for x in pnl:
        running+=x;peak=max(peak,running);dd=max(dd,peak-running)
        streak=streak+1 if x<0 else 0;longest=max(streak,longest)
    return dict(total=len(trades),complete=n,censored=len(trades)-n,wins=wins,losses=losses,breakeven=n-wins-losses,
        win_rate=wins/n if n else None,mean_net_points=mean(pnl) if n else None,mean_net_r=mean(rs) if n else None,
        net_points=math.fsum(pnl) if n else None,profit_factor=gross_gain/gross_loss if gross_loss else None,
        completed_max_drawdown_points=dd if n else None,longest_losing_streak=longest,
        ambiguous_stop_first=sum(r["ambiguous_candles"] for r in trades),
        outcomes=dict(Counter(r["reason"] for r in trades)),mean_fully_held_mfe=mean(r["mfe_points"] for r in complete) if n else None,
        mean_fully_held_mae=mean(r["mae_points"] for r in complete) if n else None)

def report(trades,skips,signals,overlap_examples):
    groups={}
    for field in ("model","regime","volatility","zone","session","month_utc"):
        buckets=defaultdict(list)
        for r in trades:
            key=session(r["entry_ts"]) if field=="session" else datetime.fromtimestamp(r["entry_ts"],timezone.utc).strftime("%Y-%m") if field=="month_utc" else r[field]
            buckets[key].append(r)
        groups[field]={k:summarize(v) for k,v in sorted(buckets.items())}
    return dict(metrics=summarize(trades),signals=signals,skips=dict(skips),groups=groups,
        trades=trades,overlap_examples=overlap_examples,
        loss_examples=[r for r in trades if r["status"]=="complete" and r["net_points"]<0][:100],
        limitations="OHLC reference-price simulations; unscored/censored paths are not losses or wins. Overlap examples are not proven missed trades.")
