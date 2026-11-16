# XAUUSD Sweep Scalp Experiment — 6-month replay

**Status: experimental strategy rejected for live use on this sample.** This is a research result, not a trading recommendation.

## Dataset and validation
- TickerLayer OHLCV: 2026-05-17 22:01 UTC through 2026-11-15 23:59 UTC.
- Bars: 178,125 × 1m; 35,767 × 5m; 12,003 × 15m; 3,085 × 1h.
- Chronological split: first 70% development, final 30% out-of-sample (cutoff 2026-09-22 01:21 UTC).
- 215 candidate trades total; 99 had 15m EMA direction opposed to the 1h regime. The 15m filter was diagnostic only, not a veto.
- Unit tests passed and the historical replay workflow completed successfully.

## Results

| Target | Costs | Sample | Trades | Win rate | Profit factor | Net R | Expectancy R/trade | Max DD R |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| 5 points | 0.00 | Development | 146 | 47.26% | 0.976 | -16.312 | -0.1117 | 25.245 |
| 5 points | 0.00 | Out-of-sample | 69 | 43.48% | 0.840 | -7.244 | -0.1050 | 12.745 |
| 5 points | 0.63 | Out-of-sample | 69 | 43.48% | 0.645 | -18.408 | -0.2668 | 20.998 |
| 10 points | 0.00 | Development | 146 | 34.93% | 1.134 | -21.146 | -0.1448 | 26.259 |
| 10 points | 0.00 | Out-of-sample | 69 | 26.09% | 0.742 | -13.514 | -0.1959 | 17.855 |
| 10 points | 0.63 | Out-of-sample | 69 | 26.09% | 0.612 | -24.677 | -0.3576 | 28.600 |

Combined gross profit factors: 0.930 (5-point target) and 0.996 (10-point target). Combined gross net R: -23.556 and -34.660 respectively. At the 0.63-point cost sensitivity, combined expectancy worsens to -0.2825R (5-point) and -0.3342R (10-point).

## Interpretation
- The softer 15m rule increased participation: 99 of 215 trades were counter to the 15m EMA direction.
- Frequency was about 1.175 trades per calendar day, but the added trades did not produce positive out-of-sample expectancy.
- Neither target is validated. The 5-point version has poor OOS PF (0.84 gross); the 10-point version is worse OOS (0.742 gross).
- Do not deploy this rule set or loosen v3 based on this experiment. The current rules need better selectivity, not simply more entries.

## Assumptions and limitations
- Entry is next 1m open after a completed FVG-retest candle.
- Stop is beyond the 5m sweep extreme by max(0.15 × ATR(5m), 0.25 points).
- Fixed 5- or 10-point take profit; 240-minute time stop; one position at a time.
- OHLC ambiguity is resolved stop-first.
- No historical bid/ask series, commission, swap, latency, or broker-specific slippage is available. 0.63 points is a sensitivity case based on one observed quote, **not** an estimate of historical average spread.
- This six-month OHLC replay does not include the separate 16 November 14:30 IST tape episode, which is outside the dataset's end date. That episode must be tested separately and is not counted in these metrics.
- The earlier v3 backtest summary was not independently verified from its artifact and is intentionally not used as a comparison baseline.
