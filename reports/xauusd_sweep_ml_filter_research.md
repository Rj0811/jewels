# XAUUSD Sweep Scalp — ML Trade-Quality Filter

**Conclusion: the model learned some ranking signal, but it did not find a profitable out-of-sample strategy. Do not deploy it live.**

## Model
- StandardScaler + L2-regularized LogisticRegression (C=0.3); intentionally simple for a small dataset.
- 10 features available at or before entry: trade direction, sweep depth/ATR, displacement/body ratio, displacement/ATR, FVG width/ATR, stop distance/ATR, 1h EMA spread/ATR, 15m alignment, and UTC hour sine/cosine.
- Target: whether a deterministic 5-point sweep candidate had positive net P&L after a 0.63-point assumed spread.
- 215 candidate trades; 99 profitable and 116 not profitable under that label.
- Chronological development/OOS split: 146 development, 69 untouched OOS (cutoff 2026-09-22 01:21 UTC).
- Within development, first 109 candidates trained the initial model; the final 37 selected the probability threshold. The model was then refit on all 146 development trades before scoring OOS.
- Threshold 0.45 selected using development validation only; it was not tuned on OOS.

## Untouched out-of-sample result

| Metric | All deterministic candidates | ML-filtered candidates |
|---|---:|---:|
| Candidate trades | 69 | 40 |
| Coverage | 100% | 58.0% |
| Win rate | 43.48% | 50.00% |
| Profit factor | 0.645 | 0.707 |
| Net R | -18.408R | -7.049R |
| Expectancy/trade | -0.2668R | -0.1762R |
| Max drawdown | 20.998R | 8.589R |
| Trades/calendar day | 1.255 | 0.727 |

OOS ranking diagnostics: ROC AUC 0.6521; Brier score 0.2331. These indicate limited ranking ability, not a profitable edge. The model filtered out 29 candidates and reduced the aggregate loss and drawdown, but the selected 40 trades still lost money (PF below 1, negative expectancy).

## Development validation
At the 0.45 threshold, the inner 37-trade validation slice selected 20 trades: 70% win rate, PF 1.299 and +0.1114R expectancy. This encouraging small validation result did not hold in the later OOS period. It is a useful example of why the holdout is decisive.

## Limitations and next step
- Only 215 events are available. This is too little data for deep learning, large ensembles, or a large feature search without severe overfitting risk.
- This is a single chronological holdout, not repeated walk-forward validation across multiple market regimes.
- OHLC-only data and a fixed 0.63-point spread sensitivity; no historical bid/ask, commission, swap, latency or broker-specific slippage.
- The strategy still generates fewer than the desired 2–3 opportunities/day, and the ML filter reduces frequency further.
- No model or strategy has been deployed and no live orders were placed.

**Decision:** keep this as a research branch. Do not connect the classifier to execution. The next useful step is to collect a longer dataset with real bid/ask and costs, then run repeated walk-forward tests with a pre-registered feature set and thresholds. Only after consistent positive net expectancy should a paper-trading stage be considered.
