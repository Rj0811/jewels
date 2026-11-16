# XAUUSD Selective Sweep Scalp — 6-month replay

**Status: not validated for live use.** This is a research-only experiment; no orders were placed.

## What changed from the first sweep experiment

This is a separate branch and leaves v3 and the previous sweep experiment unchanged. It adds:
- Hard 15m EMA direction agreement with the 1h regime.
- A 5m sweep must penetrate at least max(0.05 × ATR(5m), 0.15 points) beyond the prior 10-bar extreme and close in the outer 40% of the candle in the rejection direction.
- Stronger 1m displacement: body at least 1.50× the prior 20-bar mean and 0.55 ATR.
- Minimum FVG size of 0.05 ATR and a 20-minute retest window.
- Same next-1m-open entry, sweep-extreme stop, fixed 5/10-point targets, 240-minute time stop, one position at a time, and stop-first ambiguous-bar handling.

## Data and validation

- TickerLayer OHLCV: 2026-05-17 22:01 UTC through 2026-11-15 23:59 UTC.
- Bars: 178,125 × 1m; 35,767 × 5m; 12,003 × 15m; 3,085 × 1h.
- Chronological split: first 70% development, final 30% out-of-sample; cutoff 2026-09-22 01:21 UTC.
- 37 candidate trades total: 21 development and 16 out-of-sample.
- Out-of-sample sample is very small (16 trades); results are highly uncertain.
- Unit tests passed and the historical replay workflow completed successfully.

## Results

| Target | Spread assumption | Sample | Trades | Win rate | Profit factor | Net points | Net R | Expectancy R/trade | Max DD R | Trades/day |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 5 points | 0.00 | Development | 21 | 42.86% | 0.722 | -17.370 | -6.084 | -0.2897 | 6.985 | 0.164 |
| 5 points | 0.00 | OOS | 16 | 62.50% | 1.528 | 17.267 | 2.205 | 0.1378 | 2.000 | 0.291 |
| 5 points | 0.63 | OOS | 16 | 62.50% | 1.197 | 7.187 | 0.282 | 0.0176 | 2.464 | 0.291 |
| 10 points | 0.00 | Development | 21 | 42.86% | 1.443 | 27.630 | -0.168 | -0.0080 | 4.000 | 0.164 |
| 10 points | 0.00 | OOS | 16 | 43.75% | 1.277 | 14.622 | 2.064 | 0.1290 | 4.000 | 0.291 |
| 10 points | 0.63 | OOS | 16 | 43.75% | 1.078 | 4.542 | 0.142 | 0.0088 | 4.692 | 0.291 |

For context, combined results:
- 5-point target: 37 trades; gross PF 0.999, net R -3.879; at 0.63-point spread PF 0.780 and net R -8.416.
- 10-point target: 37 trades; gross PF 1.367, net R +1.897; at 0.63-point spread PF 1.148 but net R -2.641.

## Interpretation

- Selectivity reduced the original 215 candidates to 37 (about 0.20 trades/day), far below the desired 2–3 opportunities/day.
- The OOS segment is positive in this run, but only across 16 trades. That is not enough evidence to establish a durable edge.
- Development results are negative for the 5-point target and essentially flat/negative in R for the 10-point target. Combined results turn negative after the 0.63-point cost sensitivity.
- The 0.63-point cost is a sensitivity assumption based on one observed quote, not a historical average spread. Historical bid/ask, commissions, swaps, latency and broker slippage are unavailable.
- This result does not justify live deployment or promotion to the main strategy. Do not tune repeatedly against this same OOS window; preserve it as a holdout and obtain a fresh, later sample plus realistic broker costs before drawing conclusions.
- The 16 November tape episode is outside this dataset and was not included.

## Reproducibility

- Workflow run: https://github.com/Rj0811/jewels/actions/runs/43852593907
- Artifact: xauusd-sweep-scalp-selective (90-day retention)
