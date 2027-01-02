# JEWEL V2.2 robustness research

Frozen V2.1 A (5m directional taker ratio <=58%) baseline, verified against the
published July–November counts and net totals. Same raw XAUUSDT data, UTC
weekdays, London/overlap entry sessions, V2 sweep/displacement/structure signal,
next-open anchor gate, 5-point initial stop, 70% at +5 and 30% at +10 or
fee-aware CTC, 60-minute max hold, no same-exit-minute reentry. No live changes.

Before evaluating this round, define these finite variants:
- London only
- Opposed completed H1 EMA8 bias
- Prior 60-minute price efficiency <0.25 using completed bars through signal
- Non-extended entry: sweep depth <1 point and signal body <=2 prior ATR
- Balanced flow: directional five-minute taker ratio 45–58%
- Protect at +3: move full position stop to fee-aware CTC, keep 70/30 targets
- No progress: if MFE <1 point in first 10 filled minutes and TP1 not hit,
  exit at next minute's first print
- Full 5-point target, no partial position
- London plus protect at +3
- Full 3-point target (risk remains 5 points; targets count +3 for this variant)

All variants run independently with identical 1.18 bps per-side fee assumption;
2-sided fee based on actual weighted exit. Stress 1.5/2/4 bps uses same exits.
Early CTC can suffer crossing slippage; it is not a guaranteed zero net trade.
Every required raw minute must match OHLC and raw IDs must strictly increase.
No Delta spread, queue, funding, latency, impact or actual exchange fills.

## Selection protocol
All July–November are development, previously inspected. Minimum 5 trades
per month, positive net in each month, and pooled positive after 1.5 bps/side
stress are necessary for the development gate. Choose maximum worst monthly
mean net among qualifying cases; if none qualify, lock best adequate failed
diagnostic using same ranking. Total net breaks ties. No threshold retuning.
Only baseline and locked candidate evaluated in December; lock before outcomes
are read. December failed due to missing required raw tape before any outcomes
were evaluated. April is fixed as a replacement, not selected based on outcomes.
Use --fallback only after that documented integrity rejection. These are historical
reserved months, not prospective live proof.
No variant can be promoted by this experiment.

Run a month:
```sh
python -m unittest discover -s research/jewel_five/v22_robust -p 'test_*.py'
python research/jewel_five/v22_robust/download_inputs.py --month 2026-07 --out binance-data/2026-07
python research/jewel_five/v22_robust/run.py --month 2026-07 --data binance-data/2026-07 --out robust-results
```
Repeat July–November, then `run.py --lock --out robust-results`. Download
December and run it with the same output directory, then `run.py --finish
--out robust-results`.
