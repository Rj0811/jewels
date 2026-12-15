"""
💎 JEWELS PRO — Institutional Simulation on 6-Month XAUUSD TickerLayer Dataset
Window: May 17, 2026 – November 15, 2026 (6 Months)
"""

import os
import sys
import time
import glob
import json
import pandas as pd
import numpy as np

from ict_smc_system import (
    DataEngine,
    SMCPatternEngine,
    MTFICTStrategy,
    SMCBacktester,
)


def load_xauusd_dataset(tf: str = "5m") -> pd.DataFrame:
    pattern = f"data/xauusd/tickerlayer/{tf}/*.csv"
    files = sorted(glob.glob(pattern))
    if not files:
        raise FileNotFoundError(f"No CSV files found matching {pattern}")
    
    print(f"Loading {len(files)} files for {tf} from {pattern}...")
    dfs = [pd.read_csv(f) for f in files]
    full_df = pd.concat(dfs).drop_duplicates(subset=['timestamp']).sort_values('timestamp')
    clean_df = DataEngine.validate_ohlcv(full_df)
    return clean_df


def run_simulation():
    print("=" * 80)
    print("💎 INSTITUTIONAL 6-MONTH XAUUSD (GOLD) HISTORICAL SIMULATION")
    print("   Dataset: TickerLayer M5 & H1 (2026-05-17 to 2026-11-15)")
    print("=" * 80)

    # 1. Load lower timeframe execution data
    t0 = time.time()
    df_ltf = load_xauusd_dataset("5m")
    limit = int(os.environ.get("REPLAY_MAX_BARS", "0"))
    if limit > 0:
        df_ltf = df_ltf.iloc[:limit].copy()
    load_time = time.time() - t0
    print(f"✓ Ingested {len(df_ltf):,} 5-minute candles ({load_time:.2f}s)")
    print(f"  Start: {df_ltf.index[0]} | End: {df_ltf.index[-1]}")
    print(f"  Price Range: Low ${df_ltf['low'].min():,.2f} — High ${df_ltf['high'].max():,.2f}")

    # 2. Resample / Load 1-Hour HTF
    print("\n[Step 2] Resampling into 1-Hour HTF (Anti-Lookahead)...")
    df_htf = DataEngine.resample_candles(df_ltf, timeframe="1h")
    print(f"✓ Formed {len(df_htf):,} 1-Hour HTF candles.")

    # Archived candles are open-labelled; strategy consumes completed bars.
    df_htf = df_htf.set_index("bar_close_time")
    df_ltf.index = df_ltf.index + pd.Timedelta(minutes=5)

    # 3. Strategy Configuration
    print("\n[Step 3] Initializing Institutional SMC / ICT / MSNR Strategy...")
    strategy = MTFICTStrategy(
        htf_timeframe="1h",
        ltf_timeframe="5m",
        min_risk_reward=2.0,
        max_risk_reward=5.0,
        enforce_macro_bias=os.environ.get("REPLAY_MACRO_BIAS", "1") == "1",
        max_stop_atr=float(os.environ.get("REPLAY_MAX_STOP_ATR", "2.0")),
        trigger_mode=os.environ.get("REPLAY_TRIGGER_MODE", "reversal")
    )

    # 4. Generate Signals
    print("\n[Step 4] Executing Point-in-Time Signal Generation across 6 months...")
    sig_start = time.time()
    signals_df = strategy.generate_signals(ltf_df=df_ltf, htf_df=df_htf)
    sig_time = time.time() - sig_start
    with open("signal_diagnostics.json", "w") as f:
        json.dump(strategy.diagnostics, f, indent=2)
    print(json.dumps(strategy.diagnostics, indent=2))

    actionable = signals_df[signals_df['signal'].isin(['BUY', 'SELL'])]
    print(f"✓ Evaluated {len(signals_df):,} bars in {sig_time:.2f}s")
    print(f"✓ Generated {len(actionable)} Actionable Institutional Execution Signals.")

    # 5. Execute Event-Driven Backtest
    print("\n[Step 5] Simulating Multi-Stage Execution Engine (+2.0R TP1 Scale + Breakeven)...")
    backtester = SMCBacktester(
        initial_capital=100_000.0,
        risk_per_trade_pct=0.01,   # Strict 1% risk per trade
        slippage_pct=0.0001        # Real-world institutional slippage buffer
    )

    results = backtester.run_backtest(signals_df)
    summary = results['summary']
    trades_df = results['trades_df']

    # 6. Save trade log
    output_trades_path = "xauusd_6m_simulation_trades.csv"
    if not trades_df.empty:
        trades_df.to_csv(output_trades_path, index=False)
        print(f"✓ Saved detailed trade executions log to {output_trades_path}")

    # 7. Print Performance Analytics
    print("\n" + "=" * 80)
    print("📊 6-MONTH XAUUSD PERFORMANCE METRICS & ACCURACY")
    print("=" * 80)
    for k, v in summary.items():
        if isinstance(v, float):
            print(f"  • {k:<30}: {v:,.2f}")
        else:
            print(f"  • {k:<30}: {v}")

    # 8. Monthly & Exit Reason Breakdown
    if not trades_df.empty and 'entry_time' in trades_df.columns:
        trades_df['entry_time'] = pd.to_datetime(trades_df['entry_time'])
        trades_df['month'] = trades_df['entry_time'].dt.tz_localize(None).dt.to_period('M')

        print("\n" + "-" * 80)
        print("🎯 TRADE OUTCOME & EXIT REASON BREAKDOWN")
        print("-" * 80)
        for reason, grp in trades_df.groupby('exit_reason'):
            pct = (len(grp) / len(trades_df)) * 100
            tot_r = grp['r_multiple'].sum()
            avg_r = grp['r_multiple'].mean()
            print(f"  • {reason:<32}: {len(grp):>3} trades ({pct:>5.1f}%) | Avg R: {avg_r:>+5.2f} | Total R: {tot_r:>+6.2f}R")

        print("\n" + "-" * 80)
        print("📈 DIRECTIONAL PERFORMANCE (LONG vs SHORT)")
        print("-" * 80)
        for direction, grp in trades_df.groupby('signal_type'):
            wins = (grp['r_multiple'] > 0).sum()
            wr = (wins / len(grp)) * 100
            tot_r = grp['r_multiple'].sum()
            print(f"  • {direction:<10}: {len(grp):>3} trades | Wins: {wins:>3} | Win Rate: {wr:>5.1f}% | Total R: {tot_r:>+6.2f}R")

        print("\n" + "-" * 80)
        print("📅 MONTHLY PERFORMANCE BREAKDOWN (2026-05 to 2026-11)")
        print("-" * 80)
        monthly_rows = []
        for month, grp in trades_df.groupby('month'):
            n_t = len(grp)
            n_w = (grp['r_multiple'] > 0).sum()
            wr = (n_w / n_t) * 100 if n_t > 0 else 0
            tot_r = grp['r_multiple'].sum()
            tp_hits = (grp['exit_reason'] == 'FULL_TAKE_PROFIT').sum()
            be_hits = (grp['exit_reason'] == 'PARTIAL_TP1_THEN_BREAKEVEN').sum()
            sl_hits = (grp['exit_reason'] == 'STOP_LOSS').sum()
            monthly_rows.append({
                'Month': str(month),
                'Trades': n_t,
                'Full TP': tp_hits,
                'TP1+BE': be_hits,
                'Stop Loss': sl_hits,
                'Win Rate': f"{wr:.1f}%",
                'Net R': f"{tot_r:+.2f}R"
            })
        print(pd.DataFrame(monthly_rows).to_string(index=False))

        # Compounded equity estimate
        initial_cap = 100_000.0
        equity = initial_cap
        peak = initial_cap
        max_dd_dollars = 0.0
        max_dd_pct = 0.0
        for r in trades_df['r_multiple']:
            # 1% risk of current equity
            pnl = equity * 0.01 * r
            equity += pnl
            if equity > peak:
                peak = equity
            dd = peak - equity
            max_dd_pct = max(max_dd_pct, 100 * dd / peak if peak > 0 else 0)
            if dd > max_dd_dollars:
                max_dd_dollars = dd
        
        net_profit_dollars = equity - initial_cap
        roi_pct = (net_profit_dollars / initial_cap) * 100


        print("\n" + "-" * 80)
        print("💰 CAPITAL & COMPOUNDING SIMULATION ($100,000 Starting @ 1% Risk)")
        print("-" * 80)
        print(f"  • Starting Balance     : ${initial_cap:,.2f}")
        print(f"  • Ending Balance       : ${equity:,.2f}")
        print(f"  • Net Profit           : ${net_profit_dollars:+,.2f} ({roi_pct:+.2f}%)")
        print(f"  • Max Drawdown ($)     : ${max_dd_dollars:,.2f} ({max_dd_pct:.2f}%)")
        ratio = f"{roi_pct / max_dd_pct:.2f}x" if max_dd_pct > 0 else "N/A (zero drawdown)"
        print(f"  • Return / DD Ratio    : {ratio}")

    print("\n" + "=" * 80)


if __name__ == "__main__":
    run_simulation()
