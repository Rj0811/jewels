# XAUUSD v3 — six-month chronological backtest

- Window: 2026-05-17 22:01 UTC to 2026-11-15 23:59 UTC
- Chronological split: first 70% development; final 30% out-of-sample
- Cutoff: 2026-09-22 01:21 UTC
- Bars: 178,125 x 1m; 35,767 x 5m; 12,003 x 15m; 3,085 x 1h
- Rules: v3 hybrid; completed candles only; one position at a time
- Execution: next available 1m open after confirmed retest close
- Exits: 50% at +1R; remaining stop to breakeven; remaining 50% at +2R; 240-bar time stop
- Spread/commission/slippage: excluded as requested; gross results only

| Metric | Development (70%) | Out-of-sample (30%) | Combined |
|---|---:|---:|---:|
| Trades | 38 | 23 | 61 |
| Win rate | 52.63% | 52.17% | 52.46% |
| Profit factor | 1.462 | 1.128 | 1.335 |
| Net R | +8.319R | +1.409R | +9.728R |
| Expectancy | +0.2189R | +0.0613R | +0.1595R |
| Max drawdown | 4.5R | 3.0R | 4.5R |
| Trades per calendar day | 0.297 | 0.418 | 0.333 |

## Interpretation

The holdout is positive before costs, but the out-of-sample profit factor (1.128) and expectancy (+0.0613R/trade) are weak. Only 23 holdout trades were observed, so uncertainty is high. The strategy generated roughly one trade every 2.4 calendar days in the holdout—not the desired 2–3 trades per day. Do not loosen filters merely to force frequency.

## Limitations

- OHLC cannot reveal exact intrabar sequencing; stop-first is used when stop and target conflict.
- No historical spread, commission, swap or slippage is included.
- Missing minute intervals are not synthetically filled.
- Structural file audit passed, but completeness against every possible market candle is not guaranteed.
- This is a historical simulation, not live execution or proof of a durable edge.
- The 0.5% risk is a sizing assumption; R metrics are not compounded returns.
