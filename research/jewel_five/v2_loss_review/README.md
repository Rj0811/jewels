# JEWEL V2 loss review and causal loss-prevention tests
November 2026 only; isolate V2 entry rule, one position, UTC weekdays, next open, 60-minute timeout, 5 point target. Use existing raw baseline from exit analysis, verify its signals and entry prices.
```bash
python -m pip install numpy pandas
python research/jewel_five/download.py --out binance-nov2026
python research/jewel_five/exit_analysis/run.py --data binance-nov2026 --out jewel-exit-results
python -m unittest discover -s research/jewel_five/v2_loss_review -p 'test_*.py'
python research/jewel_five/v2_loss_review/run.py --data binance-nov2026 --raw-baseline-dir jewel-exit-results --out jewel-loss-results --tick-audit
```
356 raw baseline trades, 162 net losers, 151 stop losses. 105/151 stop exits before the swept extreme was breached, meaning fixed stop was inside sweep structure (does not prove they would recover). 219 trades with stop inside sweep, mean -1.426 net / 49.32% loss rate; 137 with stop at or beyond sweep, mean -.406 / 39.42% loss rate. Body >2 prior ATR: 77 trades, 53.25% loss rate versus 43.37% otherwise. Descriptive whole-month conditions, not causal proof.
23 configurations: original entry plus 17 preset entry filters, early CTC after +2/3/4, first-five-minute no-progress exit, variable sweep-anchor stop 1.5–8 points. Gate at least 20 executed trades and positive net mean in both Nov1–14 and 15–21. None pass. Best adequate failed candidate Europe-only. Comparison includes selected diagnostic, +3 CTC, sweep-anchor stop, sweep-distance <=5 at signal close, body <=2 prior ATR. Distance/body reporting motivated by retrospective whole-month attribution; no new selection from final week. 6,632,081 raw records / 4,426 minutes verified for comparison.
Nov22–30 net mean per trade: V2 baseline -.7418 (101); Europe -1.4788 (26); early CTC +3 -.9028 (102); sweep-anchor stop -1.2625 (51); sweep-distance <=5 -.3475 (28, total -9.729); body <=2 ATR -.7313 (85). All negative. Distance filter directionally helpful but fails discovery profit gate and not validated independently. No live engine changes.
Cost assumes 2bps each side; raw target fill at limit, stop crossing first observed print; immediate CTC assumes zero latency, no actual fee, funding, queue or impact modeled. No claim that widening stop is good. Four unit tests passed.
