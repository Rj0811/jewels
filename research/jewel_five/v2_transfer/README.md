# Transfer three user London-sweep concepts to locked V2
Original V2 and published locked 5-point direct-entry gate are controls. Test each single change relative to direct gate; no tuning.
- FVG entry: signal close must be within favorable 0–5 points of frozen sweep anchor. First confirmed directional M1 FVG midpoint formed on signal or within next 3 bars, still inside original zone and nonmarketable at confirmation. Cancel before formation if sweep anchor invalidated. Resting limit active next minute for max 5 minutes, fill on trade-through (not simple touch). One pending setup/position. If first print crosses both limit and stop, model fill and stop crossing rather than assume cancellation would win. Holding time starts from fill. Original +5 target and 5 stop.
- Session filter: keep direct gate, next-open entry only 07:00–10:30 or 13:00–17:00 UTC; exits may extend beyond window.
- Partial runner: original gate and 5 stop, 70% booked at +5, remaining 30% fee-adjusted breakeven or +10, max 60 minutes from entry.

Weekdays UTC, November prior fold boundaries; October full month. Delta 1.18 bps/side incl GST, stress 1.5/2/4 bps reprices fixed CTC. Raw Binance XAUUSDT price prints, no queue/spread/latency/impact/funding. Both months previously examined, not fresh validation. No production changes. Tests reproduce previously published original V2 and direct gate full-month net and counts.
Run:
```
pip install numpy pandas
python -m unittest discover -s research/jewel_five/v2_transfer -p 'test_*.py'
python research/jewel_five/direct_audit/download_inputs.py --out binance-data --month 2026-11
python research/jewel_five/v2_transfer/run.py --data binance-data --month 2026-11 --out jewel-transfer-results
```
Repeat October on separate directory.
