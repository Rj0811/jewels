# JEWEL V2.1 Entry Quality

Frozen research variants (no threshold search):

- control: the previous combined V2 strategy
- flow_le58 (primary): signed directional taker volume over the five completed
  one-minute candles ending at the signal close is at most 58%. Longs use
  taker buy volume, shorts use taker sell volume.
- body_le2atr (secondary): signal candle directional body at most 2 times
  the prior 20-bar mean true range.
- both (secondary): both gates, unchanged thresholds.

Each variant replays the entire eligible schedule independently; signals
filtered at the decision close do not reserve the scheduler. Existing
entry anchor gate, sessions, weekdays, 5-point initial stop, +5 TP1 (70%),
+10 TP2 (30%), fee-aware CTC after TP1 and 60-minute horizon are unchanged.
September-November already examined; November retains the earlier partition
boundaries. August 2026 was selected before reading its results, as an
earlier historical transfer month not used in this research sequence.
It is not a prospective holdout or proof of a durable edge.

Download and run a month (change the month argument as needed):

    python research/jewel_five/v21_entry_quality/download_inputs.py --out binance-data --month 2026-08
    python research/jewel_five/v21_entry_quality/run.py --data binance-data --month 2026-08 --out v21-results

Use a separate data directory per month. Run tests:

    python -m unittest discover -s research/jewel_five/v21_entry_quality -p 'test_*.py'

The workflow runs all four months independently. Results report actual
schedule changes, drawdown, stop count, TP1/TP2, and cost sensitivity.
Delta cost is assumed 1.18 bps per side, no actual Delta fills, market
spread, queue priority, funding, latency or impact. No live deployment.
