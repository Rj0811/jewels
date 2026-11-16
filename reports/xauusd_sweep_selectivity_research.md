# XAUUSD Sweep Scalp — Selectivity Filter Research

**Conclusion: no tested filter set is validated for live use.** The stricter rules reduce participation, but none produced positive out-of-sample expectancy after the 0.63-point spread sensitivity.

## Reproducibility
- Branch: `xauusd-sweep-selectivity-research`
- Source dataset: 2026-05-17 22:01 UTC to 2026-11-15 23:59 UTC; same 1m/5m/15m/1h OHLCV sample as the first sweep experiment.
- Chronological 70/30 split; OOS begins 2026-09-22 01:21 UTC.
- Five predeclared configurations; no parameter search beyond these.
- Development ranking used 5-point target net expectancy at 0.63 points assumed spread. OOS was reported separately and was not used to select the configuration.
- Unit tests passed; GitHub Actions replay succeeded (run 43851783000).

## Filters tested
- **Baseline:** displacement body >=1.15x prior 20-body average and >=0.4 ATR; 15m alignment optional; no minimum sweep depth.
- **Stronger displacement:** >=1.35x and >=0.5 ATR.
- **15m aligned:** baseline displacement, but require 15m EMA direction to agree with 1h direction (neutral 15m remains allowed).
- **Deeper sweep:** baseline displacement, sweep depth >=0.15 of 5m ATR.
- **Combined strict:** stronger displacement, FVG width >=0.05 ATR, 15m alignment, and sweep depth >=0.15 ATR.

All other rules and execution assumptions remain as in the first experiment: 5m 10-bar sweep, 1m MSS/FVG/retest, next 1m open, stop beyond sweep extreme, fixed target, stop-first ambiguity, 240-minute time stop, one position at a time.

## Five-point target, 0.63-point cost sensitivity

| Configuration | Dev trades | Dev expectancy (R) | OOS trades | OOS win rate | OOS PF | OOS expectancy (R) | OOS max DD (R) | OOS trades/day |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline | 146 | -0.2900 | 69 | 43.48% | 0.645 | -0.2668 | 20.998 | 1.255 |
| Stronger displacement | 119 | -0.2655 | 65 | 40.00% | 0.553 | -0.3426 | 23.553 | 1.182 |
| 15m aligned | 80 | -0.3108 | 45 | 40.00% | 0.568 | -0.3155 | 14.797 | 0.818 |
| Deeper sweep | 106 | -0.2534 | 46 | 47.83% | 0.743 | -0.1310 | 11.907 | 0.836 |
| Combined strict | 42 | -0.2306 | 29 | 44.83% | 0.726 | -0.2090 | 6.759 | 0.527 |

## Ten-point target, 0.63-point cost sensitivity

| Configuration | Dev expectancy (R) | Dev PF | OOS trades | OOS PF | OOS expectancy (R) |
|---|---:|---:|---:|---:|---:|
| Baseline | -0.3231 | 0.933 | 69 | 0.612 | -0.3576 |
| Stronger displacement | -0.3159 | 0.882 | 65 | 0.507 | -0.4388 |
| 15m aligned | -0.4617 | 0.687 | 45 | 0.553 | -0.3728 |
| Deeper sweep | -0.1432 | 1.017 | 46 | 0.626 | -0.3798 |
| Combined strict | -0.1099 | 1.230 | 29 | 0.714 | -0.4250 |

## What the results say
1. **Deeper sweep is the least-bad five-point candidate**, with OOS expectancy improving from -0.2668R to -0.1310R and max drawdown falling from 20.998R to 11.907R. But PF remains below 1 and expectancy remains negative after assumed costs.
2. The combined strict filter reduces OOS frequency to about 0.53 trades/day and lowers drawdown, but does not establish an edge.
3. Requiring 15m EMA alignment alone made results worse; higher-timeframe agreement is not automatically a better entry filter.
4. A development PF above 1 on the combined-strict 10-point case did not persist OOS. This is exactly why the holdout period matters.
5. None of these variants meets the desired roughly 2–3 opportunities/day, and none is profitable on the holdout after costs.

## Decision
Do not deploy any variant live and do not change v3. If research continues, the next useful step is not a wider parameter sweep. First inspect losing-trade clusters and market regimes, then define one structural hypothesis (for example, session/time-of-day or volatility regime) and test it on a newly held-out period. Historical bid/ask, commission and slippage data are still needed; 0.63 points is a single-quote sensitivity assumption, not a measured historical average spread.

The report is research-only. No live orders were placed.
