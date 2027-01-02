# EMT intrabar sweep-candle breakout

Research-only extension of the independent EMT and sweep-break branches.
No deployed JEWELS changes. Use same inspected May, September, October,
November 2026 Binance USD-M XAUUSDT data, original chronological November
folds, UTC weekday morning/overlap entry sessions, and 60-minute cap.

- Completed sweep candle reclaims prior 60-minute extreme by the original
  sweep rule (>=0.1 point excursion). Standard EMT filters remain:
  prior daily bar-VWAP proxy >=1.5 SD extension; signed taker-volume CVD
  divergence versus prior extreme; wick >=50% and volume >=1.5x prior
  60-minute median (absorption proxy, not order-book evidence).
- Within next three minute bars, act on the first ordered trade print
  strictly above sweep-candle high (long) or below low (short).
  Cancel on earlier sweep-anchor breach or if first crossing is outside
  5-point risk cap or less than 5-point room to previous completed-bar mean.
  Never use later prices to accept a prior crossing; no retry.
- Simulate entry at crossing print (no queue, latency, extra slippage).
  Evaluate stop/targets ONLY on following prints, including same minute.
  Stop at first crossing print; TP at target price. Sequential TP1/TP2
  behavior retained from baseline; runner target becomes active after TP1.
- Variants: fixed 5-point stop vs structural stop at sweep extreme
  (distance >0 and <=5). Both: 70% at +5, 30% at +10, fee-aware CTC after
  TP1, max hold through entry minute +59. One position per variant;
  no new position within prior exit minute.
- Fee 1.18 bps per side from user Delta example, stress 1.5/2 bps.
  Binance prints are not Delta execution prices; no actual funding modeled.
- Strict ID ordering and candidate-window OHLC reconciliation.
- Previously inspected months only; June failed prior integrity check.
  Research outcomes are not independent prospective validation.

Run:
```sh
python -m unittest discover -s research/jewel_five/exhaustion_mean -p 'test_*.py'
python research/jewel_five/exhaustion_mean/download_inputs.py --month 2026-11 --out binance-data/2026-11
python research/jewel_five/exhaustion_mean/intrabar_break.py --month 2026-11 --data binance-data/2026-11 --out intrabar-results
```
After all four months, use `intrabar_break.py --aggregate --out intrabar-results`.
