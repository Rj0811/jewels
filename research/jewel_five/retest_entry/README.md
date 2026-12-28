# JEWEL V2 entry retest experiment — November 2026
Research only; existing strategy unchanged. Frozen swept-liquidity anchor, wait for a directional closed candle within 4/5 points, enter at next observed open only within the zone. Cancel anchor breaches, expire after 5/10 bars, one pending setup or position. Direct entry permitted in eight configurations; mandatory retest in two. Target five points; fixed five-point stop or structural stop with 1.5–5 point risk, 60 minutes max. UTC weekdays only.

Run (from repo root):
```sh
python -m pip install numpy pandas
python -m unittest discover -s research/jewel_five/retest_entry -p 'test_*.py'
python research/jewel_five/download.py --out binance-nov2026
python research/jewel_five/retest_entry/run.py --data binance-nov2026 --out jewel-retest-results --tick-audit
```

Ten candidates screened on Nov 1–14 / 15–21, requiring at least 20 trades and positive net expectancy on BOTH periods at assumed two basis points per side. None qualified. Diagnostic maximin choice: four points, ten bars, fixed five-point stop, direct entry permitted. Nov 22–30 (already inspected in prior research, not a genuinely independent holdout), raw-trade replay of four configurations, 2,623,315 trades loaded across 2,159 required minutes, all covered.

| Configuration | Trades | Gross pts | Net pts (2 bps/side) | Net pts/trade | Net win |
|---|---:|---:|---:|---:|---:|
| V2 baseline (prior raw review) | 101 | 71.10 | -74.919 | -0.7418 | 56.44% |
| 4pt / 10m / fixed / direct allowed | 27 | 16.77 | -22.445 | -0.8313 | 55.56% |
| 5pt no-wait entry gate | 27 | 25.87 | -13.296 | -0.4924 | 59.26% |
| 5pt mandatory retest fixed | 33 | 3.30 | -44.484 | -1.3480 | 51.52% |
| 5pt mandatory retest structural | 28 | 0.27 | -40.264 | -1.4380 | 42.86% |

The no-wait gate also requires next-open price inside the zone, unlike the previous signal-close-only filter. Lower total loss is in part a consequence of fewer trades. No candidate is promoted. Do not optimize this month repeatedly; independent chronological evaluation needed. OHLC development uses adverse-first; raw replay audits exit order and scheduled entry, not actual limit queue, latency, impact or fees. Cost is hypothetical and funding excluded.
