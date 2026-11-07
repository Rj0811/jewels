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
    exit_time: Optional[pd.Timestamp] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None  # 'TAKE_PROFIT', 'STOP_LOSS', 'OPEN'
    pnl_points: Optional[float] = None
    pnl_pct: Optional[float] = None
    r_multiple: Optional[float] = None
    bars_held: int = 0
    is_closed: bool = False


class SMCBacktester:
    """
    Simulates execution of ICT / SMC trades on OHLCV data.
    """

    def __init__(
        self,
        initial_capital: float = 100_000.0,
        risk_per_trade_pct: float = 0.01,  # 1% risk per trade
        slippage_pct: float = 0.0001
    ):
        self.initial_capital = initial_capital
        self.risk_per_trade_pct = risk_per_trade_pct
        self.slippage_pct = slippage_pct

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
                    # Check SL first (conservative execution assumption)
                    if curr_l <= sl:
                        open_trade.exit_time = t
                        open_trade.exit_price = sl * (1.0 - self.slippage_pct)
                        open_trade.exit_reason = 'STOP_LOSS'
                        open_trade.pnl_points = open_trade.exit_price - entry
                        open_trade.pnl_pct = (open_trade.exit_price - entry) / entry
                        risk_points = abs(entry - sl)
                        open_trade.r_multiple = -1.0 if risk_points > 0 else 0.0
                        open_trade.is_closed = True
                        trades.append(open_trade)
                        open_trade = None

                    elif curr_h >= tp:
                        open_trade.exit_time = t
                        open_trade.exit_price = tp * (1.0 - self.slippage_pct)
                        open_trade.exit_reason = 'TAKE_PROFIT'
                        open_trade.pnl_points = open_trade.exit_price - entry
                        open_trade.pnl_pct = (open_trade.exit_price - entry) / entry
                        risk_points = abs(entry - sl)
                        open_trade.r_multiple = open_trade.planned_rr
                        open_trade.is_closed = True
                        trades.append(open_trade)
                        open_trade = None

                elif open_trade.signal_type == 'SELL':
                    if curr_h >= sl:
                        open_trade.exit_time = t
                        open_trade.exit_price = sl * (1.0 + self.slippage_pct)
                        open_trade.exit_reason = 'STOP_LOSS'
                        open_trade.pnl_points = entry - open_trade.exit_price
                        open_trade.pnl_pct = (entry - open_trade.exit_price) / entry
                        risk_points = abs(sl - entry)
                        open_trade.r_multiple = -1.0 if risk_points > 0 else 0.0
                        open_trade.is_closed = True
                        trades.append(open_trade)
                        open_trade = None

                    elif curr_l <= tp:
                        open_trade.exit_time = t
                        open_trade.exit_price = tp * (1.0 + self.slippage_pct)
                        open_trade.exit_reason = 'TAKE_PROFIT'
                        open_trade.pnl_points = entry - open_trade.exit_price
                        open_trade.pnl_pct = (entry - open_trade.exit_price) / entry
                        risk_points = abs(sl - entry)
                        open_trade.r_multiple = open_trade.planned_rr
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
                    planned_rr=rr
                )
                trade_counter += 1

        # Close any lingering trade at the end of dataset
        if open_trade is not None:
            last_c = closes[-1]
            open_trade.exit_time = times[-1]
            open_trade.exit_price = last_c
            open_trade.exit_reason = 'DATASET_END'
            entry = open_trade.entry_price
            sl = open_trade.stop_loss
            risk = abs(entry - sl)
            if open_trade.signal_type == 'BUY':
                open_trade.pnl_points = last_c - entry
                open_trade.pnl_pct = (last_c - entry) / entry
                open_trade.r_multiple = (last_c - entry) / risk if risk > 0 else 0.0
            else:
                open_trade.pnl_points = entry - last_c
                open_trade.pnl_pct = (entry - last_c) / entry
                open_trade.r_multiple = (entry - last_c) / risk if risk > 0 else 0.0
            open_trade.is_closed = True
            trades.append(open_trade)

        # Convert to DataFrame
        trades_df = pd.DataFrame([vars(tr) for tr in trades])

        # Compute summary metrics
        summary = self._compute_metrics(trades_df)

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
        running_max = np.maximum.accumulate(cum_r)
        drawdown = running_max - cum_r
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
