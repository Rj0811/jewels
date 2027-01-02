# Standalone exhaustion mean reversion (research only)

No changes to the deployed engine, V3 replay, or order routing. The primary
hypothesis is full_exhaustion, not whichever ablation has the highest P&L.

- Binance USD-M XAUUSDT 1-minute bars and raw trades, SHA-256 verified.
- Daily UTC typical-price volume-weighted mean and weighted standard deviation,
  lagged one bar. This is a bar VWAP proxy rather than tick VWAP.
- Weekday entry sessions: 07:00–10:30 and 13:00–17:00 UTC.
- Sweep and reclaim prior 60-minute extreme by >=0.1 point; wick reaches
  >=1.5 prior standard deviations from mean. Bullish/bearish mirror.
- Confirm within 1–3 closed bars: directional close beyond sweep midpoint with
  no intervening breach of sweep extreme. Entry at next open conditional on
  anchor distance <=5 points and at least 5 points of room to prior mean.
- CVD divergence: cumulative signed taker base volume within UTC day improves
  relative to prior extreme for long (opposite for short).
- Absorption proxy: wick >=50% of bar range and volume >=1.5x prior 60-minute
  median. Not proof of resting-order absorption.
- Compare sweep/mean only, CVD added, absorption added, and both (primary).
- One position per variant, fixed 5-point stop, 70% at +5, remainder at +10
  or fee-aware breakeven, 60-minute maximum. Entries cannot overlap.
- Raw ordered print path resolves stop/target sequencing; target at limit
  price, stop at first crossing print; no queue/latency/spread model.
- Fees 1.18 bps per side based on supplied Delta example, stress at 1.5/2 bps.
  No actual Delta fills/funding modeled; P&L in points per unit, not levered ROI.
- September–November previously inspected; November split into chronological
  discovery/validation/holdout as before. June attempted but archive contained
  duplicate trade IDs with inconsistent prices, so excluded. May chosen as
  replacement historical transfer month before seeing its results.
- Raw trade IDs must be strictly increasing; all candidate-window minute OHLC
  must reconcile to archived candles; otherwise fail closed.

Run locally (Python 3.11+, pandas, numpy):

```sh
python -m unittest discover -s research/jewel_five/exhaustion_mean -p 'test_*.py'
python research/jewel_five/exhaustion_mean/download_inputs.py --month 2026-11 --out binance-data/2026-11
python research/jewel_five/exhaustion_mean/run.py --month 2026-11 --data binance-data/2026-11 --out exhaustion-results
```

Run all configured months then use `run.py --aggregate --out exhaustion-results`.
No promotion to production is authorized by this experiment.
