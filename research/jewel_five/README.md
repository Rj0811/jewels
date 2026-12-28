# JEWEL FIVE — research only (XAUUSDT)
This isolated experiment is not wired to the production strategy engine. It cannot place orders.

Run from repository root (Python 3.11+):
```bash
python -m pip install numpy pandas
python research/jewel_five/download.py --out binance-nov2026
python -m unittest discover -s research/jewel_five -p 'test_*.py'
python research/jewel_five/discover.py --data binance-nov2026 --out jewel-five-results --tick-audit
```
The download uses curl and SHA-256 verification. Approx. 627 MB compressed. Existing verified files are reused. Data is not committed. The research split is intentionally fixed to November 2026 UTC; a new month requires a separate locked evaluation.

## Experiment
- 16 causal rules × 2 maximum holding periods (30 and 60 minutes), fixed target/stop 5 price points each, both directions.
- Completed 1-minute candles, entry at next bar open, weekdays UTC, at most one active position, no positions extending into weekends or across fold boundaries.
- 15/60-period prior extrema, EMA trend/pullback, breakout, liquidity sweep, five-minute taker volume imbalance, rolling volume, order-book imbalance (±1% archived bands), lagged OI, mark/index basis and premium. Funding feature loaded but not used in the candidate rules; aggregate trades downloaded but not used (raw tape used instead).
- Select by maximin mean net points on Nov 1–14 and Nov 15–21 with at least 20 trades and positive expectancy in both; if none pass, report best diagnostic hypothesis instead. Nov 22–30 holdout evaluated only after selection. Assumed cost 2 bps per side; sensitivity 0/1/2/4 bps.
- Minute replay stop first when both touched, stop gap fills worse of stop/open, targets at target, timeout at close. Raw trade audit checks entry and exit-minute price tape and first barrier crossing on the selected holdout trades.
- No actual funding cash flows, queue position, order latency, precision/size/liquidation or verified account fee schedule modeled. No market impact or guarantee of limit fills. No machine-learning model or higher-timeframe trendline/FVG rules in this isolated experiment.

## Result
32 candidates, zero passed the cost-adjusted eligibility gate. Best failed hypothesis: sweep60, i.e. pierce prior 60-bar high/low and close back inside with reversal candle; maximum 60 minutes. Not a recommended live strategy.
Raw-tape holdout: 160 trades, 80 target hits, net -205.818 points, PF 0.581 with 2 bps per side; gross +24.93 points. 305 unique entry/exit minutes checked; zero missing or mismatched entries, 28 exit prices changed.
See results/summary.json for full metrics; no promotion allowed.
