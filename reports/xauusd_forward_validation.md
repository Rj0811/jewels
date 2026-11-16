# XAUUSD Sweep Scalp — Forward Validation Log

**Status: insufficient sample; not validated for live use.** This is a fresh forward-period check after the six-month research window, not a new profitability claim.

## New data captured

- Date: 2026-11-16 UTC.
- 1m bars: 664 (00:00–11:03 UTC); 5m: 133; 15m: 45; 1h: 12.
- The 1m replay produced only **2 candidate trades** through 11:03 UTC.
- One live quote observation at 2026-11-16 11:04:47.639 UTC: bid 3870.74, ask 3871.90, spread **1.16 points**.
- An hourly quote-sampling task has been started to build a real spread distribution over time. The current 1.16-point reading is one observation, not a historical average.

## Forward-period replay

The rule set and thresholds were frozen from the prior experiment. No tuning was performed on this new day. Entries were evaluated with the existing 5- and 10-point targets and costs of 0, 0.63 points (prior sensitivity assumption), and 1.16 points (the single observed quote).

### Baseline rule set

| Target | Spread assumption | Trades | Win rate | Profit factor | Net points | Expectancy (R/trade) |
|---|---:|---:|---:|---:|---:|---:|
| 5 points | 0.00 | 2 | 50% | 1.550 | +1.775 | -0.2688R |
| 5 points | 0.63 | 2 | 50% | 1.134 | +0.515 | -0.3957R |
| 5 points | 1.16 | 2 | 50% | 0.876 | -0.545 | -0.5023R |
| 10 points | 0.00 | 2 | 50% | 3.101 | +6.775 | -0.0376R |
| 10 points | 0.63 | 2 | 50% | 2.431 | +5.515 | -0.1644R |
| 10 points | 1.16 | 2 | 50% | 2.016 | +4.455 | -0.2711R |

### Larger-FVG filter

The larger-FVG filter selected only **1 of the 2** forward-period candidates, and that trade hit its stop.

| Target | Spread assumption | Trades | Net points | Expectancy (R/trade) |
|---|---:|---:|---:|---:|
| 5 points | 0.00 | 1 | -3.225 | -1.0000R |
| 5 points | 0.63 | 1 | -3.855 | -1.1954R |
| 5 points | 1.16 | 1 | -4.385 | -1.3597R |
| 10 points | 0.00 | 1 | -3.225 | -1.0000R |
| 10 points | 0.63 | 1 | -3.855 | -1.1954R |
| 10 points | 1.16 | 1 | -4.385 | -1.3597R |

## Interpretation

- This very small sample is **not statistically meaningful**. Two baseline trades and one filtered trade cannot confirm or disprove an edge.
- It does not confirm the larger-FVG improvement seen in the earlier six-month OOS replay; the one selected trade lost.
- The live quote spread of 1.16 points is materially wider than the earlier 0.63-point sensitivity assumption. Applying it to this tiny sample makes the 5-point baseline negative in net points and more negative in R.
- The profit-factor and R-expectancy columns can move differently because the trades have different stop distances. R expectancy is the more useful risk-normalized comparison here.
- Keep v3 and the experimental rules unchanged. No live deployment or trading action is recommended from these results.

## Ongoing collection and limitations

- Hourly XAUUSD bid/ask observations are being collected on branch `xauusd-forward-validation` into `data/xauusd/forward_validation/quotes_2026-11.csv`.
- The replay workflow re-runs when new quote observations are committed, using the median observed spread as an additional sensitivity case.
- OHLC bars still do not provide historical bid/ask at each entry/exit, commissions, swap, latency, or broker-specific slippage. Hourly snapshots build a spread distribution but do not reconstruct exact trade-time execution costs.
- Continue collecting genuinely unseen sessions before making any strategy decision. Do not retune thresholds against this forward period.
