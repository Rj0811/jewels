# Delta fee comparison of frozen JEWEL research
Standard research assumption for Delta XAUTUSD: 1 bp base fee per side + 18% GST = 1.18 bps per side (0.0118%), 2.36 bps round trip at unchanged price. Fee on entry and exit notionals per unit is (entry + weighted exit) * 1.18 / 10000. Source: user-provided Delta order preview of $0.47 estimated fee on $3,997.11; fee rounded on screen. Funding and slippage are not assumed zero in live trading; excluded from this fee-only model. Stress test 1.5 and 2 bps per side; actual exchange/account conditions may differ.

Run from repo root:
```
python -m unittest discover -s research/jewel_five/delta_cost -p 'test_*.py'
python research/jewel_five/delta_cost/reprice.py --out jewel-delta-results
```

66 rows, 9 research source summaries. Original strategy schedules and fee-dependent exits (including CTC based on former rate) are frozen. This is aggregate fee repricing, not raw market replay. Original research and production settings unchanged. Rounded old totals mean minor approximation; no win rate, drawdown or profit factor at new fee inferred. Raw and OHLC distinguished. Same already inspected November Binance XAUUSDT data, not Delta execution data. V4 train_check is not full first period; strict V4 is a small final-period sample.

Final Nov 22–30 raw replay aggregate repricing: V2 -15.051, V3 -23.053, V4 -41.989, strict V4 +10.535 (10 trades), strong displacement +16.211 (35 trades), distance <=5 signal filter +6.917 (28 trades), direct next-open gate +2.762 (27 trades). Strong displacement is still -42.123 across all November; V2 -143.750. V3 was positive on both earlier OHLC periods but negative on raw final period. None here is a confirmed robust profitable strategy, no promotion.

Use this cost convention for future Delta-specific research, with funding/spread/slippage separately and fee-aware CTC recomputed in any future actual strategy rerun.
