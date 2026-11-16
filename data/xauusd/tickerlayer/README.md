# XAUUSD TickerLayer historical dataset

- Instrument: XAUUSD (gold spot/CFD symbol as exposed by TickerLayer)
- Source: TickerLayer historical OHLCV aggregate endpoint
- Collection window: 2026-05-16 through 2026-11-15 (UTC dates, inclusive)
- Intervals: 1m, 5m, 15m, 1h
- Format: CSV, one file per bounded date range
- Columns: `timestamp,open,high,low,close,volume`
- Timestamp: ISO-8601 UTC bar-start time
- Volume: source-reported aggregate volume; blank if unavailable

## Layout

- `1m/` — small 3-calendar-day slices to stay below the provider's 5,000-bar response limit
- `5m/` — 15-calendar-day slices
- `15m/` — 45-calendar-day slices
- `1h/` — roughly 3-month slices

## Reuse

Backtests should load these checked-in CSVs instead of repeatedly requesting the same historical bars from TickerLayer. Keep the original source timestamps and sort/deduplicate by timestamp before resampling or replaying. Missing periods can reflect market closures, weekends, or source coverage; do not synthesize candles without an explicit policy.

## Execution-cost caveat

Historical bid/ask quotes and historical spreads were not included. Per the current backtest scope, spread costs are intentionally ignored. This means results are gross price-action results, not executable net returns. Commission, slippage, financing, and broker-specific contract settings are also not represented.

## Integrity notes

Each request was made with ascending timestamp order and a 5,000-bar limit. The date slices were selected so each response reported no next page / overflow. CSVs preserve OHLCV values returned by the provider. This is a research dataset, not a live price feed or investment recommendation.
