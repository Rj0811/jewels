import sys, json, argparse
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pandas as pd
from run_xauusd_simulation import load_xauusd_dataset
from ict_smc_system import DataEngine, MTFICTStrategy, SMCBacktester

p = argparse.ArgumentParser()
p.add_argument("--clock", choices=["legacy", "closed"], required=True)
p.add_argument("--bars", type=int, default=6000)
args = p.parse_args()
raw = load_xauusd_dataset("5m")
if args.bars:
    raw = raw.iloc[:args.bars]
htf = DataEngine.resample_candles(raw, timeframe="1h")
if args.clock == "closed":
    htf.index = htf.index + pd.Timedelta(hours=1)
    raw.index = raw.index + pd.Timedelta(minutes=5)
strategy = MTFICTStrategy(htf_timeframe="1h", ltf_timeframe="5m", min_risk_reward=2.0, max_risk_reward=5.0)
signals = strategy.generate_signals(ltf_df=raw, htf_df=htf)
# Context uses only completed bars; no outcomes enter feature calculations.
close = raw.close
tr = pd.concat([raw.high-raw.low,(raw.high-close.shift()).abs(),(raw.low-close.shift()).abs()],axis=1).max(axis=1)
atr = tr.rolling(14).mean()
context = pd.DataFrame(index=raw.index)
context["volatility"] = pd.cut(atr/atr.rolling(288).median(),[0,0.8,1.2,float("inf")],labels=["low","normal","high"])
context["trend"] = pd.cut((close-close.shift(48)).abs()/atr,[0,2,5,float("inf")],labels=["range","mixed","directional"],include_lowest=True)
context["session"] = pd.cut(raw.index.hour,[-1,6,11,16,23],labels=["00-06 UTC","07-11 UTC","12-16 UTC","17-23 UTC"])
cutoff_unseen = pd.Timestamp("2026-01-15", tz="UTC")
signals = signals.loc[signals.index > cutoff_unseen].copy()
raw = raw.loc[raw.index > cutoff_unseen]
result = SMCBacktester(initial_capital=100000, risk_per_trade_pct=0.01, slippage_pct=0.0001).run_backtest(signals)
signals.to_csv("comparison_signals.csv")
result["trades_df"].to_csv("comparison_trades.csv", index=False)
report = {"clock":args.clock,"bars":len(raw),"start":str(raw.index[0]),"end":str(raw.index[-1]),"signals":int(signals.signal.isin(["BUY","SELL"]).sum()),"summary":result["summary"],"diagnostics":getattr(strategy,"diagnostics",{})}
saved = Path("xauusd_6m_simulation_trades.csv")
if saved.exists():
    old = pd.read_csv(saved)
    if "r_multiple" in old:
        report["saved_reference"] = {"trades":len(old),"net_r":float(old.r_multiple.sum()),"win_rate":float((old.r_multiple>0).mean()),"strategy_labels":old.strategy.value_counts().to_dict() if "strategy" in old else {}}
Path("comparison.json").write_text(json.dumps(report,indent=2,default=str))
from conservative_execution import execute, summarize
minute = load_xauusd_dataset("1m")
# Execution rows are labelled by close; decisions at a 5m close become
# pending orders after that minute, filled at the following minute open.
minute.index = minute.index + pd.Timedelta(minutes=1)
minute = minute.loc[(minute.index >= signals.index[0]) & (minute.index <= signals.index[-1])].copy()
for col in ("signal", "stop_loss", "take_profit"):
    minute[col] = signals[col].reindex(minute.index)
minute["signal"] = minute["signal"].fillna("HOLD")
actionable = signals[signals.signal.isin(["BUY","SELL"])]
report["minute_alignment"] = {"minute_bars":len(minute),"source_signals":len(actionable),"aligned_signals":int(minute.signal.isin(["BUY","SELL"]).sum()),"missing_signal_minutes":int((~actionable.index.isin(minute.index)).sum())}
for bps in (0, 1, 2, 5):
    trades = execute(minute, cost_bps=bps)
    trades.to_csv(f"comparison_execution_{bps}bps.csv", index=False)
    report[f"execution_{bps}bps"] = summarize(trades)
    if bps == 2 and not trades.empty:
        annotated = trades.join(context,on="signal_time")
        annotated["direction"] = annotated.side.map({1:"BUY",-1:"SELL"})
        annotated.to_csv("comparison_context.csv",index=False)
        report["context_diagnostics"] = {col:{str(k):summarize(g) for k,g in annotated.groupby(col,observed=True,dropna=False)} for col in ("volatility","trend","session","direction")}
    cutoff = signals.index[int(len(signals)*0.7)]
    report["chronological_cutoff"] = str(cutoff)
    if not trades.empty:
        report[f"split_{bps}bps"] = {
            "development": summarize(trades[trades.entry_time < cutoff]),
            "holdout": summarize(trades[trades.entry_time >= cutoff]),
            "monthly": {str(month): summarize(group) for month,group in trades.groupby(trades.entry_time.dt.strftime("%Y-%m"))}
        }
Path("comparison.json").write_text(json.dumps(report,indent=2,default=str))
print(json.dumps(report,indent=2,default=str))
