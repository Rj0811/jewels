# JEWEL FIVE V2 — November-only retrospective research
From repository root:
```bash
python -m pip install numpy pandas
python research/jewel_five/download.py --out binance-nov2026
python -m unittest discover -s research/jewel_five -p 'test_*.py'
python -m unittest discover -s research/jewel_five/v2 -p 'test_*.py'
python research/jewel_five/v2/run.py --data binance-nov2026 --out jewel-v2-results --tick-audit
```
Uses November 2026 only, exactly 43,200 UTC candles, weekday entries, one position, target/stop 5 price points, next-minute entry and 30/60m maximum holding. Same assumed costs (2 bps each side) as V1. No December inputs.
V2 tests 14 rule families at 2 horizons. Components: completed hourly EMA bias, 60-minute liquidity sweep, ATR-scaled displacement and break of previous 5-bar high/low, confirmed 2-left/2-right swing pivots, projected two-pivot trendlines, FVG/IFVG/BPR zone retests, five-minute taker imbalance, archived depth imbalance, and volatility/activity gate. These are explicit simplified algorithmic definitions, not a comprehensive implementation of all discretionary variants. Not all concepts are required simultaneously; the full-confluence rule is tested separately.
Selection: minimum 20 trades and positive cost-adjusted mean in both development periods (Nov 1–14 and 15–21); if no passing rule, report best diagnostic by maximin mean net. Nov 22–30 is only a retrospective comparison, because V1 already examined it.
Result: zero passing configs. Best failed diagnostic is sweep_displacement_structure, 60m horizon. Raw-tape comparison: V2 101 trades, gross +71.10 points, net -74.919 points, PF 0.726 at 2 bps/side; V1 160 trades, gross +24.93, net -205.818, PF 0.581. 196 raw entry/exit minutes audited, 0 missing or entry mismatches, 18 adjusted exits. Eight unit tests passed across V1/V2.
No funding cash flows, latency, limit queue, size, market impact or verified account-specific fee assumptions. No live engine integration or promotion. Actual independent forward test only after locking a candidate on November.
