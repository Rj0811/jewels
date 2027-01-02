# Sweep-candle break research

Research only, independent of live JEWELS. Binance XAUUSDT 1m candles
and raw trade prints retained from the exhaustion study (May, September,
October, November 2026). All months have been seen previously; no
out-of-sample claim. June excluded in prior study due to raw trade ID issues.

## Fixed rules
- Weekdays, London 07:00–10:30 UTC and overlap 13:00–17:00 UTC.
- Sweep prior 60 completed same-day minute extremes by at least 0.1 point
  and close back beyond the swept level. Short mirror.
- The sweep candle high is bullish breakout level, low bearish.
- Within the next three candles, require first directional close beyond
  relevant trigger, no intervening breach of sweep extreme.
- Midpoint control uses sweep midpoint; break uses opposite sweep extreme.
- Hold waits exactly one more complete candle after first breakout, which
  must close beyond the breakout level without breaching sweep anchor.
  No retry after failed hold. No additional body-size or order-flow filter
  in pure variants, so entry change is isolated.
- Enter next open conditional on anchor distance (0,5] points. Same 5 point
  stop, 70% at +5; fee-aware CTC after TP1; 30% at +10, 60-minute max.
  One position per variant; no overlapping minute-level entries.
- Exhaustion variants additionally require previous daily VWAP proxy
  deviation >=1.5 SD, CVD divergence, wick/volume absorption proxy, and
  5-point room to mean. Original full exhaustion midpoint is the comparison
  from previous results.
- Fee 1.18 bps per side, assumed from user's Delta estimate. Raw trade
  ordered first stop crossing, target fills assumed at limit. No actual
  Delta fills, spread, queue, latency, or funding modeled.
- Required raw minute OHLC reconciliation and strict trade ID order.
- Original November chronological folds preserved.

Run:
```sh
python -m unittest discover -s research/jewel_five/exhaustion_mean -p 'test_*.py'
python research/jewel_five/exhaustion_mean/download_inputs.py --month 2026-11 --out binance-data/2026-11
python research/jewel_five/exhaustion_mean/sweep_break.py --month 2026-11 --data binance-data/2026-11 --out sweep-results
```

After all four months, use `sweep_break.py --aggregate --out sweep-results`.
