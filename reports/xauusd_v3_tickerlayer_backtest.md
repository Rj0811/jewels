# XAUUSD v3 hybrid — TickerLayer historical replay

## Scope

- Instrument: XAUUSD (normal spot gold), TickerLayer `commodities` asset class.
- Sample window: 2026-10-27 00:00 UTC through 2026-11-16 09:37 UTC.
- Bars retrieved: 19,659 x 1m; 3,946 x 5m; 1,324 x 15m; 341 x 1h.
- Style: hybrid 1H regime / 15m alignment / 5m liquidity sweep / 1m displacement and FVG rejection.
- Moderate risk assumption: 0.5% account risk per initial stop.
- One position at a time; no overlapping trades.

## Rules tested

1. Only fully closed candles are eligible.
2. 1H regime uses close relative to EMA20 and EMA50.
3. 15m confirms the direction with close relative to EMA20 and EMA20 slope.
4. A 5m liquidity sweep uses a 10-bar lookback and is valid only after the sweep candle has closed.
5. Each sweep expires after 8 completed 5m bars (40 minutes); it can generate no more than one entry.
6. The first qualifying 1m displacement/FVG within 15 minutes after sweep confirmation is locked. Displacement body must be at least 1.25x the preceding 20-bar average body and 0.5x ATR(14); FVG size must be at least 0.03x ATR(14).
7. Entry requires a later FVG overlap, close on the favourable side of the FVG midpoint, and a directional rejection candle.
8. Stop is beyond the sweep extreme with a 0.15x 5m ATR buffer (or minimum 0.005% price buffer).
9. Exit model: 50% at 1R; move remaining stop to breakeven; final 50% at 2R; otherwise time out after 240 one-minute bars. Stop is prioritised if stop and target are both touched in one bar.

## Results

| Metric | Result |
|---|---:|
| Entries | 8 |
| Closed trades | 8 |
| Profitable trades | 4 |
| Losing trades | 4 |
| Win rate (positive-R outcomes) | 50.0% |
| Net result | +1.00R gross |
| Average result | +0.125R / trade |
| Profit factor | 1.25 |
| Maximum drawdown | 2.00R |
| Exit mix | 3 partial + 2R target; 1 partial + breakeven; 4 stops |

The sample is too small to establish an edge. The result is positive before transaction costs but weak and highly uncertain.

## Cost sensitivity

The TickerLayer snapshot at replay time showed a bid/ask spread of approximately $0.53. Average initial stop distance in the replay was approximately $7.10, or 0.0747R per trade if the current spread were applied once to every trade. That illustrative constant-spread sensitivity reduces the sample result from +1.00R to approximately +0.40R.

This is not a true historical cost-adjusted backtest: no historical bid/ask series was available, and commissions, slippage and other execution costs are excluded.

## Important limitations

- This is an independent replay implementation matching the Python rules, not a run inside the deployed server.
- One-minute OHLC bars cannot reveal exact intrabar price ordering; conservative stop-first handling is used.
- The 8-trade sample is not statistically meaningful and has not been validated on an unseen period.
- Parameters were selected for a balanced/moderate profile, not optimized for maximum returns.
- No live orders are placed. The 0.5% risk value is a sizing assumption, not a broker-enforced limit.

## Next validation

Collect a longer sample (ideally 6–12 months), obtain historical bid/ask or realistic spread assumptions, split development and out-of-sample periods, and compare the partial-exit model with a fixed 2R exit and a time-based exit without tuning on the holdout period.
