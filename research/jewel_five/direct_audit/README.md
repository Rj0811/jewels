# Locked direct entry validation
Research only. Freeze the prior V2 next-open direct gate: original sweep + displacement + structure signal unchanged, original swept anchor, signal close AND next observed open must lie within 0–5 favorable points of anchor (strictly above zero). No retracement wait. Five-point target/stop, 60-minute max hold, UTC weekdays only, no overlap. No trade selection or retuning based on outcome. Compare original V2 raw replay. Delta fee 1.18 bps per side incl GST, stress 1.5/2/4 bps. Fee on actual entry/exit. Actual Delta spread/slippage/funding not modelled; idealized Binance print execution.

November full-month raw audit retains earlier fold boundaries and must reproduce previously published final-period counts and net at old 2 bps. October full month chosen as independent of this research sequence before viewing its outcomes; one continuous fold, same frozen logic. Both use Binance XAUUSDT, not Delta XAUTUSD. Only two archives (1m klines and raw trades) required per month. Existing checksum verification reused. No other indicators or filters added.

Run from repo root:
```
pip install numpy pandas
python -m unittest discover -s research/jewel_five/direct_audit -p 'test_*.py'
python research/jewel_five/direct_audit/download_inputs.py --out binance-nov --month 2026-11
python research/jewel_five/direct_audit/run.py --data binance-nov --month 2026-11 --out jewel-direct-results
python research/jewel_five/direct_audit/download_inputs.py --out binance-oct --month 2026-10
python research/jewel_five/direct_audit/run.py --data binance-oct --month 2026-10 --out jewel-direct-results
```
