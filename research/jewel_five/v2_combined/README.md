# Frozen V2: London/NY session + partial runner
Combine the two independently tested concepts, no threshold tuning: original V2 liquidity sweep/displacement/structure; original five-point next-open gate; UTC weekdays; entry only 07:00–10:30 or 13:00–17:00; fixed 5-point stop, 70% at +5, remaining 30% at fee-adjusted break-even or +10, 60-minute max hold. Compare original V2, direct gate, session only, partial runner only. All original control metrics reproduced in Oct/Nov. September chosen as fresh historical month before viewing any outcomes, no retune after. November folds unchanged, October/September continuous full-month folds. Raw Binance XAUUSDT, hypothetical Delta fee 1.18 bps/side, 1.5/2/4 stress on same exits. Simulated print execution, no queue, spread, latency, market impact or funding, no actual Delta fills. No production or live changes.

Run from root:
```
pip install numpy pandas
python -m unittest discover -s research/jewel_five/v2_combined -p 'test_*.py'
python research/jewel_five/v2_combined/download_inputs.py --out binance-data --month 2026-09
python research/jewel_five/v2_combined/run.py --data binance-data --month 2026-09 --out jewel-combined-results
```
For Oct/Nov, repeat with each respective month and separate data directory. Results do not authorize live deployment.
