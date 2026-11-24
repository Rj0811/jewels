"""
Backtesting & Execution Simulation Engine for ICT / SMC Signals.

Evaluates rule-based signals bar-by-bar:
- Validates SL / TP triggers on high/low intraday candle moves
- Tracks trade duration, slippage, and R-multiple returns
- Generates quantitative performance metrics (Win Rate, Profit Factor, Expectancy, Max Drawdown)
- Produces full Trade Log and Equity Curve DataFrames.
"""

from dataclasses import dataclass
from typing import Dict, List, Optional
import numpy as np
import pandas as pd


@dataclass
class TradeRecord:
    trade_id: int
    signal_type: str
    entry_time: pd.Timestamp
    entry_price: float
    stop_loss: float
    take_profit: float
    planned_rr: float
    strategy: str = "reversal"
    initial_sl: float = 0.0
    tp1_hit: bool = False
    tp1_price: Optional[float] = None
    tp1_time: Optional[pd.Timestamp] = None
    be_moved: bool = False
    exit_time: Optional[pd.Timestamp] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None  # 'TAKE_PROFIT', 'STOP_LOSS', 'PARTIAL_TP1_THEN_BREAKEVEN', 'OPEN'
    pnl_points: Optional[float] = None
    pnl_pct: Optional[float] = None
    r_multiple: Optional[float] = None
    bars_held: int = 0
    is_closed: bool = False


class SMCBacktester:
    """
    Simulates execution of ICT / SMC trades on OHLCV data with
    institutional Multi-Stage Take Profit & Breakeven scaling.
    """

    def __init__(
        self,
        initial_capital: float = 100_000.0,
        risk_per_trade_pct: float = 0.01,  # 1% risk per trade
        slippage_pct: float = 0.0001,
        enable_partial_tp: bool = True,
        tp1_ratio: float = 0.5,
        tp1_r_target: float = 2.0,
        move_be_after_tp1: bool = True
    ):
        self.initial_capital = initial_capital
        self.risk_per_trade_pct = risk_per_trade_pct
        self.slippage_pct = slippage_pct
        self.enable_partial_tp = enable_partial_tp
        self.tp1_ratio = tp1_ratio
        self.tp1_r_target = tp1_r_target
        self.move_be_after_tp1 = move_be_after_tp1

    def run_backtest(
        self,
        df_signals: pd.DataFrame
    ) -> Dict[str, object]:
        """
        Executes backtest over signal dataframe.

        Returns:
        --------
        dict:
            - 'summary': dictionary of quantitative performance metrics
            - 'trades_df': DataFrame of all completed and open trades
            - 'equity_curve': Series of cumulative R equity
        """
        df = df_signals.copy()
        trades: List[TradeRecord] = []
        open_trade: Optional[TradeRecord] = None
        trade_counter = 1

        times = df.index
        highs = df['high'].values
        lows = df['low'].values
        closes = df['close'].values
        opens = df['open'].values
        signals = df['signal'].values
        entry_prices = df['entry_price'].values
        stop_losses = df['stop_loss'].values
        take_profits = df['take_profit'].values
        rrs = df['risk_reward'].values
        strategies = df['strategy'].fillna('reversal').astype(str).values if 'strategy' in df.columns else ['reversal'] * len(df)

        n = len(df)

        for i in range(n):
            t = times[i]
            curr_h = highs[i]
            curr_l = lows[i]
            curr_c = closes[i]

            # 1. Manage active open trade
            if open_trade is not None:
                open_trade.bars_held += 1
                sl = open_trade.stop_loss
                tp = open_trade.take_profit
                entry = open_trade.entry_price

                if open_trade.signal_type == 'BUY':
                    init_risk = abs(entry - open_trade.initial_sl)
                    tp1_target = entry + (init_risk * self.tp1_r_target)

                    # Check TP1 milestone (take partial profit and secure Breakeven)
                    # Conservative OHLC rule: if the original stop is also touched in this bar,
                    # assume the adverse stop happened before TP1 (intrabar order is unknown).
                    if self.enable_partial_tp and not open_trade.tp1_hit and curr_h >= tp1_target and curr_l > open_trade.stop_loss:
                        open_trade.tp1_hit = True
                        open_trade.tp1_price = tp1_target
                        open_trade.tp1_time = t
                        if self.move_be_after_tp1:
                            open_trade.stop_loss = entry * (1.0 + self.slippage_pct)
                            open_trade.be_moved = True

                    # Check Stop Loss
                    if curr_l <= open_trade.stop_loss:
                        open_trade.exit_time = t
                        open_trade.exit_price = open_trade.stop_loss * (1.0 - self.slippage_pct)
                        open_trade.pnl_points = open_trade.exit_price - entry
                        open_trade.pnl_pct = (open_trade.exit_price - entry) / entry
                        if open_trade.tp1_hit:
                            # 50% secured at TP1 R, remaining 50% closed at BE
                            open_trade.r_multiple = round(self.tp1_ratio * self.tp1_r_target, 2)
                            open_trade.exit_reason = 'PARTIAL_TP1_THEN_BREAKEVEN'
                        else:
                            open_trade.r_multiple = -1.0
                            open_trade.exit_reason = 'STOP_LOSS'
                        open_trade.is_closed = True
                        trades.append(open_trade)
                        open_trade = None

                    # Check Full Take Profit Target
                    elif curr_h >= tp:
                        open_trade.exit_time = t
                        open_trade.exit_price = tp * (1.0 - self.slippage_pct)
                        open_trade.pnl_points = open_trade.exit_price - entry
                        open_trade.pnl_pct = (open_trade.exit_price - entry) / entry
                        if open_trade.tp1_hit:
                            open_trade.r_multiple = round(
                                self.tp1_ratio * self.tp1_r_target + (1.0 - self.tp1_ratio) * open_trade.planned_rr, 2
                            )
                            open_trade.exit_reason = 'FULL_TAKE_PROFIT'
                        else:
                            open_trade.r_multiple = open_trade.planned_rr
                            open_trade.exit_reason = 'TAKE_PROFIT'
                        open_trade.is_closed = True
                        trades.append(open_trade)
                        open_trade = None

                elif open_trade.signal_type == 'SELL':
                    init_risk = abs(open_trade.initial_sl - entry)
                    tp1_target = entry - (init_risk * self.tp1_r_target)

                    # Check TP1 milestone
                    # Conservative OHLC rule: if the original stop is also touched in this bar,
                    # assume the adverse stop happened before TP1 (intrabar order is unknown).
                    if self.enable_partial_tp and not open_trade.tp1_hit and curr_l <= tp1_target and curr_h < open_trade.stop_loss:
                        open_trade.tp1_hit = True
                        open_trade.tp1_price = tp1_target
                        open_trade.tp1_time = t
                        if self.move_be_after_tp1:
                            open_trade.stop_loss = entry * (1.0 - self.slippage_pct)
                            open_trade.be_moved = True

                    # Check Stop Loss
                    if curr_h >= open_trade.stop_loss:
                        open_trade.exit_time = t
                        open_trade.exit_price = open_trade.stop_loss * (1.0 + self.slippage_pct)
                        open_trade.pnl_points = entry - open_trade.exit_price
                        open_trade.pnl_pct = (entry - open_trade.exit_price) / entry
                        if open_trade.tp1_hit:
                            open_trade.r_multiple = round(self.tp1_ratio * self.tp1_r_target, 2)
                            open_trade.exit_reason = 'PARTIAL_TP1_THEN_BREAKEVEN'
                        else:
                            open_trade.r_multiple = -1.0
                            open_trade.exit_reason = 'STOP_LOSS'
                        open_trade.is_closed = True
                        trades.append(open_trade)
                        open_trade = None

                    # Check Full Take Profit Target
                    elif curr_l <= tp:
                        open_trade.exit_time = t
                        open_trade.exit_price = tp * (1.0 + self.slippage_pct)
                        open_trade.pnl_points = entry - open_trade.exit_price
                        open_trade.pnl_pct = (entry - open_trade.exit_price) / entry
                        if open_trade.tp1_hit:
                            open_trade.r_multiple = round(
                                self.tp1_ratio * self.tp1_r_target + (1.0 - self.tp1_ratio) * open_trade.planned_rr, 2
                            )
                            open_trade.exit_reason = 'FULL_TAKE_PROFIT'
                        else:
                            open_trade.r_multiple = open_trade.planned_rr
                            open_trade.exit_reason = 'TAKE_PROFIT'
                        open_trade.is_closed = True
                        trades.append(open_trade)
                        open_trade = None

            # 2. Check for new signal entry (only if no trade is currently open)
            if open_trade is None and signals[i] in ['BUY', 'SELL']:
                sig = signals[i]
                ep = entry_prices[i]
                sl = stop_losses[i]
                tp = take_profits[i]
                rr = rrs[i]

                # Adjust entry with slippage
                adj_entry = ep * (1.0 + self.slippage_pct) if sig == 'BUY' else ep * (1.0 - self.slippage_pct)

                open_trade = TradeRecord(
                    trade_id=trade_counter,
                    signal_type=sig,
                    entry_time=t,
                    entry_price=adj_entry,
                    stop_loss=sl,
                    take_profit=tp,
                    planned_rr=rr,
                    strategy=strategies[i] or 'reversal',
                    initial_sl=sl
                )
                trade_counter += 1

        # Close any lingering trade at the end of dataset
        if open_trade is not None:
            last_c = closes[-1]
            entry = open_trade.entry_price
            # Use the original risk denominator even if TP1 moved the active stop
            # to breakeven; otherwise end-of-data R is artificially inflated.
            initial_risk = abs(entry - open_trade.initial_sl)
            exit_fill = (
                last_c * (1.0 - self.slippage_pct)
                if open_trade.signal_type == 'BUY'
                else last_c * (1.0 + self.slippage_pct)
            )
            open_trade.exit_time = times[-1]
            open_trade.exit_price = exit_fill
            open_trade.exit_reason = 'DATASET_END'
            if open_trade.signal_type == 'BUY':
                remaining_r = (exit_fill - entry) / initial_risk if initial_risk > 0 else 0.0
                open_trade.pnl_points = exit_fill - entry
                open_trade.pnl_pct = (exit_fill - entry) / entry
            else:
                remaining_r = (entry - exit_fill) / initial_risk if initial_risk > 0 else 0.0
                open_trade.pnl_points = entry - exit_fill
                open_trade.pnl_pct = (entry - exit_fill) / entry
            if open_trade.tp1_hit:
                open_trade.r_multiple = round(
                    self.tp1_ratio * self.tp1_r_target + (1.0 - self.tp1_ratio) * remaining_r, 4
                )
            else:
                open_trade.r_multiple = round(remaining_r, 4)
            open_trade.is_closed = True
            trades.append(open_trade)

        # Convert to DataFrame
        trades_df = pd.DataFrame([vars(tr) for tr in trades])

        # Compute summary metrics
        summary = self._compute_metrics(trades_df)
        if not trades_df.empty and 'strategy' in trades_df.columns:
            summary['by_strategy'] = {
                str(name): self._compute_metrics(group.reset_index(drop=True))
                for name, group in trades_df.groupby('strategy', sort=True)
            }
        else:
            summary['by_strategy'] = {}

        # Build equity curve
        if not trades_df.empty and 'r_multiple' in trades_df.columns:
            trades_df['cumulative_r'] = trades_df['r_multiple'].cumsum()
            equity_curve = trades_df.set_index('exit_time')['cumulative_r']
        else:
            equity_curve = pd.Series(dtype=float)

        return {
            'summary': summary,
            'trades_df': trades_df,
            'equity_curve': equity_curve
        }

    def _compute_metrics(self, trades_df: pd.DataFrame) -> Dict[str, float]:
        """Calculates institutional performance statistics."""
        if trades_df.empty:
            return {
                'total_trades': 0,
                'win_rate_pct': 0.0,
                'profit_factor': 0.0,
                'total_r_return': 0.0,
                'expectancy_r': 0.0,
                'max_drawdown_r': 0.0,
                'avg_trade_bars': 0.0
            }

        total_trades = len(trades_df)
        wins = trades_df[trades_df['r_multiple'] > 0]
        losses = trades_df[trades_df['r_multiple'] <= 0]

        win_count = len(wins)
        loss_count = len(losses)
        win_rate = (win_count / total_trades) * 100.0 if total_trades > 0 else 0.0

        gross_profit_r = wins['r_multiple'].sum() if not wins.empty else 0.0
        gross_loss_r = abs(losses['r_multiple'].sum()) if not losses.empty else 0.0

        profit_factor = (gross_profit_r / gross_loss_r) if gross_loss_r > 0 else (999.0 if gross_profit_r > 0 else 0.0)
        total_r = trades_df['r_multiple'].sum()
        expectancy = total_r / total_trades if total_trades > 0 else 0.0

        # Drawdown calculation
        cum_r = trades_df['r_multiple'].cumsum()
        # Include starting equity (0R) in the running peak so an initial loss
        # is counted as drawdown rather than becoming the new high-water mark.
        running_max = np.maximum.accumulate(np.concatenate(([0.0], cum_r.to_numpy())))[1:]
        drawdown = running_max - cum_r.to_numpy()
        max_dd_r = float(drawdown.max()) if len(drawdown) > 0 else 0.0

        avg_bars = float(trades_df['bars_held'].mean()) if total_trades > 0 else 0.0

        return {
            'total_trades': total_trades,
            'win_count': win_count,
            'loss_count': loss_count,
            'win_rate_pct': round(win_rate, 2),
            'profit_factor': round(profit_factor, 2),
            'total_r_return': round(float(total_r), 2),
            'expectancy_r': round(float(expectancy), 2),
            'max_drawdown_r': round(max_dd_r, 2),
            'avg_bars_held': round(avg_bars, 1)
        }
