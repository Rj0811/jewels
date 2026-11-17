"""
Institutional ICT / SMC Quantitative Trading System — Execution Runner.

Demonstrates:
1. Generation / ingestion of 5-minute OHLCV candles
2. Clean Resampling into 1-Hour HTF without lookahead bias
3. Institutional Pattern Recognition (MSS, FVG, Order Blocks, Liquidity Pools)
4. Multi-Timeframe Strategy Execution (HTF Bias + POI Tap -> LTF MSS Trigger)
5. Event-Driven Backtesting and Performance Analytics
"""

import sys
import pandas as pd
from ict_smc_system import (
    DataEngine,
    SMCPatternEngine,
    MTFICTStrategy,
    SMCBacktester,
    generate_synthetic_ict_data
)


def main():
    print("=" * 75)
    print("💎 INSTITUTIONAL ICT / SMC QUANTITATIVE TRADING SYSTEM")
    print("=" * 75)

    # 1. Generate / Load Granular Lower-Timeframe Data (5-minute candles)
    print("\n[Step 1] Ingesting / Generating 5-minute Granular OHLCV Data...")
    df_5m = generate_synthetic_ict_data(n_bars=3000, start_price=2650.0, timeframe_minutes=5, seed=101)
    print(f"✓ Loaded {len(df_5m)} 5-minute bars from {df_5m.index[0]} to {df_5m.index[-1]}")

    # 2. Resample Data to Higher Timeframe (1-Hour) cleanly
    print("\n[Step 2] Resampling into Higher Timeframe (1-Hour) without Lookahead Bias...")
    df_1h = DataEngine.resample_candles(df_5m, timeframe="1h")
    print(f"✓ Aggregated into {len(df_1h)} 1-Hour candles.")
    print("  First 3 HTF candles with explicit completion timestamps:")
    print(df_1h[['open', 'high', 'low', 'close', 'bar_open_time', 'bar_close_time']].head(3).to_string())

    # 3. Core Pattern Recognition on HTF
    print("\n[Step 3] Running ICT / SMC Pattern Recognition on HTF...")
    pattern_engine = SMCPatternEngine(
        swing_left_bars=3,
        swing_right_bars=3,
        displacement_threshold=1.2,
        fvg_min_gap_pct=0.0002
    )

    htf_swings = pattern_engine.detect_swings(df_1h)
    htf_fvgs = pattern_engine.detect_fvgs(df_1h)
    htf_mss = pattern_engine.detect_mss(df_1h, htf_swings)
    htf_obs = pattern_engine.detect_order_blocks(df_1h, htf_mss, htf_fvgs)
    htf_pools = pattern_engine.detect_liquidity_pools(df_1h, htf_swings)
    dealing_range = pattern_engine.calculate_dealing_range(htf_swings)

    print(f"✓ Swings Detected: {len(htf_swings)}")
    print(f"✓ Market Structure Shifts (MSS / CHoCH): {len(htf_mss)}")
    print(f"✓ Fair Value Gaps (FVG): {len(htf_fvgs)} ({sum(1 for f in htf_fvgs if not f.mitigated)} unmitigated)")
    print(f"✓ Order Blocks (OB): {len(htf_obs)} ({sum(1 for o in htf_obs if not o.mitigated)} unmitigated)")
    print(f"✓ Liquidity Pools (BSL/SSL): {len(htf_pools)}")

    if dealing_range:
        print(f"✓ Active Dealing Range: [{dealing_range.swing_low:.2f} - {dealing_range.swing_high:.2f}]")
        print(f"  • Equilibrium (50%): {dealing_range.equilibrium:.2f}")
        print(f"  • OTE Zone (61.8% - 78.6%): {dealing_range.ote_618:.2f} - {dealing_range.ote_786:.2f}")

    # 4. Top-Down Multi-Timeframe Strategy Execution
    print("\n[Step 4] Executing Top-Down MTF Strategy (HTF Bias + POI Tap -> LTF MSS Trigger)...")
    strategy = MTFICTStrategy(
        htf_timeframe="1h",
        ltf_timeframe="5m",
        min_risk_reward=2.0,
        pattern_engine=pattern_engine
    )

    signals_df = strategy.generate_signals(ltf_df=df_5m, htf_df=df_1h)
    actionable_signals = signals_df[signals_df['signal'].isin(['BUY', 'SELL'])]
    print(f"✓ Evaluated {len(signals_df)} LTF bars.")
    print(f"✓ Generated {len(actionable_signals)} Actionable Trade Signals.")

    if not actionable_signals.empty:
        sample_cols = ['signal', 'entry_price', 'stop_loss', 'take_profit', 'risk_reward', 'htf_bias', 'htf_zone', 'htf_active_poi']
        print("\nSample Actionable Signals:")
        print(actionable_signals[sample_cols].head(5).to_string())

    # 5. Backtesting and Quantitative Performance Evaluation
    print("\n[Step 5] Simulating Execution and Computing Performance Metrics...")
    backtester = SMCBacktester(
        initial_capital=100_000.0,
        risk_per_trade_pct=0.01,
        slippage_pct=0.0001
    )

    bt_results = backtester.run_backtest(signals_df)
    summary = bt_results['summary']
    trades_df = bt_results['trades_df']

    print("\n" + "=" * 50)
    print("📊 QUANTITATIVE PERFORMANCE SUMMARY")
    print("=" * 50)
    for k, v in summary.items():
        label = k.replace('_', ' ').title()
        print(f"{label:<25}: {v}")
    print("=" * 50)

    if not trades_df.empty:
        print("\nSample Trade Log (First 5 Trades):")
        display_cols = ['trade_id', 'signal_type', 'entry_time', 'entry_price', 'exit_time', 'exit_price', 'exit_reason', 'planned_rr', 'r_multiple']
        print(trades_df[display_cols].head(5).to_string(index=False))

    # Save output artifacts
    output_signals_path = "c:/Users/Ankita/Documents/raj/trading/ict_signals_output.csv"
    output_trades_path = "c:/Users/Ankita/Documents/raj/trading/ict_trades_log.csv"
    signals_df.to_csv(output_signals_path)
    trades_df.to_csv(output_trades_path)
    print(f"\n✓ Saved Signals DataFrame to: {output_signals_path}")
    print(f"✓ Saved Trade Log to: {output_trades_path}")

    # 6. Telegram Bot Integration Status
    from ict_smc_system import telegram_notifier
    tg_stat = telegram_notifier.get_status()
    if tg_stat['enabled']:
        print(f"\n✓ Telegram Alerts Stream: ACTIVE (Connected to Chat ID {tg_stat['chatId']})")
    else:
        print(f"\nℹ Telegram Alerts Stream: STANDBY (Configure token & chat ID in Jewels UI or .env to stream executions)")

    print("\nSystem execution completed successfully! 💎")


if __name__ == '__main__':
    main()
