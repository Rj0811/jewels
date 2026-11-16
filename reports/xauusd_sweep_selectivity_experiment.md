# XAUUSD Sweep Scalp — Selectivity Filter Experiment

**Conclusion: no filter tested is ready for live use.** The larger-FVG filter improved the out-of-sample statistics modestly, but expectancy and profit factor remained negative after even the zero-cost replay.

## Method

- Same OHLCV dataset and chronological 70/30 split as the prior sweep-scalp replay: 2026-05-17 22:01 UTC to 2026-11-15 23:59 UTC; OOS begins 2026-09-22 01:21 UTC.
- Same entry, stop, target, time-stop, one-position-at-a-time, and stop-first assumptions.
- Six predeclared variants: baseline; 15m EMA aligned; stronger displacement (body >= 1.5x prior 20-bar average and >= 0.55 ATR); larger FVG (>= 0.10 ATR); and two combinations.
- Evaluated 5- and 10-point targets, both at zero spread and at a 0.63-point spread sensitivity. The 0.63 figure is from one observed quote, not historical spread data.
- All variants use the same OOS dates. This is a filter comparison, not proof of a durable edge; thresholds have not been independently validated on another market period.

## Out-of-sample results — zero spread

| Filter | Target | Trades | Win rate | Profit factor | Expectancy (R/trade) | Max DD (R) |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 5 | 69 | 43.48% | 0.840 | -0.1050 | 12.745 |
| 15m aligned | 5 | 43 | 39.53% | 0.728 | -0.1454 | 10.158 |
| Strong displacement | 5 | 52 | 36.54% | 0.618 | -0.2388 | 14.438 |
| Larger FVG | 5 | 53 | 45.28% | 0.938 | -0.0924 | 9.559 |
| Aligned + strong | 5 | 36 | 36.11% | 0.604 | -0.2205 | 9.306 |
| Aligned + strong + larger FVG | 5 | 29 | 37.93% | 0.661 | -0.2221 | 6.440 |
| Baseline | 10 | 69 | 26.09% | 0.742 | -0.1959 | 17.855 |
| 15m aligned | 10 | 43 | 23.26% | 0.626 | -0.2234 | 13.827 |
| Strong displacement | 10 | 52 | 23.08% | 0.621 | -0.2746 | 16.084 |
| Larger FVG | 10 | 53 | 28.30% | 0.834 | -0.1250 | 13.433 |
| Aligned + strong | 10 | 36 | 19.44% | 0.481 | -0.3721 | 13.397 |
| Aligned + strong + larger FVG | 10 | 29 | 20.69% | 0.505 | -0.3333 | 9.664 |

## Cost sensitivity — larger-FVG filter

| Target | OOS trades | Profit factor | Expectancy (R/trade) | Max DD (R) |
|---|---:|---:|---:|---:|
| 5 points, 0.63 cost | 53 | 0.717 | -0.2557 | 16.662 |
| 10 points, 0.63 cost | 53 | 0.687 | -0.2883 | 20.661 |

## Interpretation

- **Larger FVG was the least-bad filter**, not a profitable one: OOS PF improved from 0.840 to 0.938 for the 5-point target and from 0.742 to 0.834 for the 10-point target, before costs.
- It reduced OOS participation from 69 to 53 trades (about 0.96 trades/day). OOS expectancy remained negative at both targets.
- 15m alignment alone made results worse. Stronger displacement alone and the combinations also made results worse.
- At the 0.63-point cost sensitivity, the larger-FVG filter still had materially negative expectancy.
- Therefore, **do not deploy this experiment live and do not change v3**. The result does not support a reliable 2–3 trades/day system at 5–10 points on this dataset.

## Limitations

OHLC-only replay cannot reconstruct historical bid/ask, intrabar sequencing, commission, swap, latency, or broker-specific slippage. Stop-first handling is conservative for bars touching both stop and target, but cannot replace tick data. The sample is one six-month period and these filter comparisons are not an independent replication. The separate 16 November tape episode is not included because the dataset ends on 15 November.
