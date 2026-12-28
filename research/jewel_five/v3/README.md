# JEWEL FIVE V3 — November only
Research isolated from live engine. V2's entry rule is locked: sweep_displacement_structure.
Run from repository root:
```bash
python -m pip install numpy pandas
python research/jewel_five/download.py --out binance-nov2026
python -m unittest discover -s research/jewel_five -p 'test_*.py'
python -m unittest discover -s research/jewel_five/v2 -p 'test_*.py'
python -m unittest discover -s research/jewel_five/v3 -p 'test_*.py'
python research/jewel_five/v3/run.py --data binance-nov2026 --out jewel-v3-results --tick-audit
```
40 configurations: fixed 5 point stop, confirmed 2-left/2-right pivot, previous five-bar extreme, or pivot with cost-adjusted payoff filter; crossed with 100% at +5 or 50% at +5 with remainder +10 and 3-point trailing stop (breakeven floor after TP1, trail updated on completed bars); five UTC session windows. Structural stops use 0.1 ATR buffer (minimum .1 point); skip risk outside 1.5–8 points. The cost gate requires estimated net TP1 payoff/stop loss >= .65, not a probability model. Session window is for entry; 60-minute timeout. Weekday UTC entries only, no position crosses weekend or fold. No overlapping positions, next-minute open, conservative OHLC stop-first, weighted exit costs per original unit.
Select: at least 20 trades and positive net mean in both Nov 1–14 and 15–21. If no passing case, rank adequate samples by worse of two development means, evaluate one failed diagnostic on Nov 22–30. No independent holdout (V1/V2 already inspected the period).
Result: zero qualifying. Best failed diagnostic: fixed5/full5/europe (08:00–13:00 UTC, 13:30–18:30 IST). 26 comparison trades, gross -0.90, net -38.448 at 2 bps per side, net mean -1.4788, PF .541. V2 -0.7418 per trade; V3 is worse per trade despite smaller total loss on fewer trades. Retain V2 as baseline, neither approved for live.
Full raw replay checked all 1,305 possible minutes, 1,682,922 raw trades, no missing minute or entry mismatch. Raw fill for a stop at first observed crossing; target at assumed limit. No bid/ask order queue, latency, funding cash flows, size or actual verified account fee. Five V3 unit tests passed. Data not committed.
