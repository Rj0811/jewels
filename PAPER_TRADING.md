# Jewels Pro — paper trade journal

## Current scope

Jewels records strategy-generated simulated trades locally. Delta is used only as a public market-data source for candles and prices. Jewels does not submit orders, create positions, or maintain a paper account at Delta.

For now, the journal tracks:
- Symbol, direction, timeframe, entry, stop-loss and take-profit.
- Trade open/close timestamps and exit price.
- TP1 partial exit and final outcome.
- Gross simulated P&L in R and USD, plus win/loss and trade counts.

Gross P&L is calculated from the strategy's simulated entry/exit levels and configured paper notional. It is not exchange-reconciled.

## Deferred

Brokerage, maker/taker fees, GST, funding payments, slippage/contract multipliers, and a formal cash ledger are intentionally deferred. They are not included in current P&L. We will add them after observing and validating the trade log and gross strategy performance.

## Safety

- Paper mode only; no broker order placement.
- Delta public market data only.
- Default tracked symbol: `XAUTUSD`; `JEWELS_SYMBOL` may override it, with strict dashboard/config symbol matching.
- Candle timestamps are normalized from seconds, milliseconds or microseconds to Unix seconds. Delta candle timestamps are treated as candle-start times; the signal candle is excluded from post-entry TP/SL scanning.
