import sys, json, argparse, os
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
strategy = MTFICTStrategy(htf_timeframe="1h", ltf_timeframe="5m", min_risk_reward=2.0, max_risk_reward=5.0, enforce_macro_bias=os.getenv("PROFILE") == "macro", enforce_killzones=os.getenv("PROFILE") == "session")
signals = strategy.generate_signals(ltf_df=raw, htf_df=htf)
# Compare full-history decisions with independently recomputed prefixes.
audit = []
for fraction in (0.50, 0.90):
    n = int(len(raw)*fraction)
    prefix = raw.iloc[:n].copy()
    end = prefix.index[-1]
    prior_htf = htf.loc[htf.index <= end].copy()
    fresh = MTFICTStrategy(htf_timeframe="1h", ltf_timeframe="5m", min_risk_reward=2.0, max_risk_reward=5.0, enforce_macro_bias=os.getenv("PROFILE") == "macro", enforce_killzones=os.getenv("PROFILE") == "session")
    replay = fresh.generate_signals(ltf_df=prefix, htf_df=prior_htf)
    a = signals.loc[prefix.index]
    b = replay.reindex(prefix.index)
    mismatch = a.signal.ne(b.signal)
    active = a.signal.isin(["BUY","SELL"]) & b.signal.isin(["BUY","SELL"])
    import numpy as np
    for col in ("entry_price","stop_loss","take_profit","risk_reward"):
        mismatch |= active & ~np.isclose(a[col].astype(float), b[col].astype(float), rtol=1e-10, atol=1e-10, equal_nan=True)
    audit.append({"end":str(end),"bars":n,"mismatches":int(mismatch.sum()),"examples":[str(t) for t in a.index[mismatch][:20]]})
Path("comparison_causality.json").write_text(json.dumps(audit,indent=2))
print("CAUSALITY AUDIT",json.dumps(audit))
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
minute_history = minute.copy()
minute = minute.loc[(minute.index >= signals.index[0]) & (minute.index <= signals.index[-1])].copy()
for col in ("signal", "stop_loss", "take_profit"):
    minute[col] = signals[col].reindex(minute.index)
minute["signal"] = minute["signal"].fillna("HOLD")
actionable = signals[signals.signal.isin(["BUY","SELL"])]
report["minute_alignment"] = {"minute_bars":len(minute),"source_signals":len(actionable),"aligned_signals":int(minute.signal.isin(["BUY","SELL"]).sum()),"missing_signal_minutes":int((~actionable.index.isin(minute.index)).sum())}
report["signal_directions"] = actionable.signal.value_counts().to_dict()
report["profile"] = os.getenv("PROFILE", "baseline")
report["causality_audit"] = audit
assert not any(a["mismatches"] for a in audit), "Causality regression"
report["missing_signal_details"] = actionable.loc[~actionable.index.isin(minute.index), ["signal","stop_loss","take_profit"]].reset_index().astype(str).to_dict("records")
from structural_stops import structural_signals
# Frozen contextual features computed only from completed 5m bars.
trend = raw.close.ewm(span=48,adjust=False).mean()
trend_slope = trend.diff(12)
vol = (raw.high-raw.low).rolling(24).mean()
vol_ref = vol.rolling(288,min_periods=48).median()
context = pd.DataFrame({"trend":trend_slope,"vol_ratio":vol/vol_ref}).reindex(minute.index,method="ffill")
for tf in (5,):
    for buffer in (0.1,):
        label = f"swing_{tf}m_buffer_{buffer}"
        structural = structural_signals(minute, minute_history, tf, buffer)
        report[label+"_signals"] = int(structural.signal.isin(["BUY","SELL"]).sum())
        # Fixed context score: direction alignment, normal volatility, macro agreement.
        macro = signals.htf_bias.reindex(minute.index,method="ffill")
        aligned = (structural.signal.eq("BUY") & context.trend.gt(0)) | (structural.signal.eq("SELL") & context.trend.lt(0))
        macro_aligned = (structural.signal.eq("BUY") & macro.eq("BULLISH")) | (structural.signal.eq("SELL") & macro.eq("BEARISH"))
        score = aligned.astype(int) + context.vol_ratio.between(.5,2).astype(int) + macro_aligned.astype(int)
        contextual = structural.copy()
        contextual.loc[score.lt(2),"signal"] = "HOLD"
        for name, candidate in (("frozen_control",structural),("contextual",contextual)):
            for bps in (0,2,5):
                tr = execute(candidate,cost_bps=bps,exit_profile="one_r_structure")
                key = f"{name}_{bps}bps"
                report[key] = summarize(tr)
                tr.to_csv(f"comparison_{key}.csv",index=False)
                if not tr.empty:
                    report[key+"_periods"] = {label:summarize(tr[(tr.entry_time>=pd.Timestamp(start,tz="UTC")) & (tr.entry_time<pd.Timestamp(end,tz="UTC"))]) for label,start,end in (("early","2026-01-15","2026-05-16"),("middle","2026-05-16","2026-11-16"),("late","2026-11-16","2026-12-15"))}
                    report[key+"_directions"] = {str(side):summarize(group) for side,group in tr.groupby("side")}
        for direction in ("BUY","SELL"):
            isolated = structural.copy()
            isolated.loc[isolated.signal.ne(direction),"signal"] = "HOLD"
            for bps in (0,2,5):
                isolated_trades = execute(isolated,cost_bps=bps,exit_profile="one_r_structure")
                key = f"{label}_{direction}_isolated_{bps}bps"
                report[key] = summarize(isolated_trades)
                cutoff = signals.index[int(len(signals)*0.7)]
                if not isolated_trades.empty:
                    report[key+"_split"] = {"development":summarize(isolated_trades[isolated_trades.entry_time<cutoff]),"holdout":summarize(isolated_trades[isolated_trades.entry_time>=cutoff])}
        for bps in (2,):
            for mode in ("one_r_be","one_r_trail"):
                trades_struct = execute(structural,cost_bps=bps,exit_profile=mode)
                key = f"{label}_{mode}_{bps}bps"
                report[key] = summarize(trades_struct)
                if not trades_struct.empty:
                    report[key+"_directions"] = {str(side):summarize(group) for side,group in trades_struct.groupby("side")}
                trades_struct.to_csv(f"comparison_{key}.csv",index=False)
                cutoff = signals.index[int(len(signals)*0.7)]
                if not trades_struct.empty:
                    report[key+"_split"] = {"development":summarize(trades_struct[trades_struct.entry_time<cutoff]),"holdout":summarize(trades_struct[trades_struct.entry_time>=cutoff])}
for bps in (2,):
    trades = execute(minute, cost_bps=bps)
    for exit_profile in ("one_r_be", "one_r_trail"):
        alternative = execute(minute, cost_bps=bps, exit_profile=exit_profile)
        alternative.to_csv(f"comparison_{exit_profile}_{bps}bps.csv", index=False)
        report[f"{exit_profile}_{bps}bps"] = summarize(alternative)
        split_at = signals.index[int(len(signals)*0.7)]
        if not alternative.empty:
            report[f"{exit_profile}_split_{bps}bps"] = { "development": summarize(alternative[alternative.entry_time < split_at]), "holdout": summarize(alternative[alternative.entry_time >= split_at]) }
    trades.to_csv(f"comparison_execution_{bps}bps.csv", index=False)
    report[f"execution_{bps}bps"] = summarize(trades)
    if not trades.empty:
        report[f"execution_directions_{bps}bps"] = {str(side):summarize(group) for side,group in trades.groupby("side")}
    cutoff = signals.index[int(len(signals)*0.7)]
    report["chronological_cutoff"] = str(cutoff)
    if not trades.empty:
        report[f"split_{bps}bps"] = {
            "development": summarize(trades[trades.entry_time < cutoff]),
            "holdout": summarize(trades[trades.entry_time >= cutoff]),
            "monthly": {str(month): summarize(group) for month,group in trades.groupby(trades.entry_time.dt.strftime("%Y-%m"))}
        }
if os.getenv("PROFILE")=="macro":
    from liquidity_displacement import generate
    for mode in ("FVG","IFVG","BPR"):
        independent=generate(raw,htf,mode)
        n=int(len(raw)*.7)
        prefix=generate(raw.iloc[:n],htf.loc[htf.index<=raw.index[n-1]],mode)
        pd.testing.assert_frame_equal(independent.iloc[:n],prefix)
        candidate=minute.copy()
        for col in ("signal","stop_loss","take_profit"):
            candidate[col]=independent[col].reindex(candidate.index)
        candidate["signal"]=candidate.signal.fillna("HOLD")
        report[mode+"_signals"]=int(independent.signal.isin(["BUY","SELL"]).sum())
        report[mode+"_aligned"]=int(candidate.signal.isin(["BUY","SELL"]).sum())
        candidate=structural_signals(candidate,minute_history,5,.1)
        for bps in (0,2,5):
            tr=execute(candidate,cost_bps=bps,exit_profile="one_r_structure")
            key=f"liquidity_{mode}_{bps}bps"
            report[key]=summarize(tr)
            tr.to_csv(f"comparison_{key}.csv",index=False)
            if not tr.empty:
                report[key+"_periods"]={label:summarize(tr[(tr.entry_time>=pd.Timestamp(start,tz="UTC")) & (tr.entry_time<pd.Timestamp(end,tz="UTC"))]) for label,start,end in (("early","2026-01-15","2026-05-16"),("middle","2026-05-16","2026-11-16"),("late","2026-11-16","2026-12-15"))}
Path("comparison.json").write_text(json.dumps(report,indent=2,default=str))
print(json.dumps(report,indent=2,default=str))
