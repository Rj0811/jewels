# London sweep strategy: one-factor variants
Control = original session_sweep. Five separate changes, each compared to the control; no combined optimization or post-result tuning.
- M5 sweep: complete 5m bars, prior confirmed M5 swing, sweep + next two M5 bars reclaim, M5 taker share. Safe M15 EMA from latest completed candle.
- FVG entry: M1 directional 3-candle gap midpoint from sweep onward, may wait up to three additional M1 bars after base confirmation; invalidated gap excluded, nonmarketable limit. Five-minute order expiry starts after confirmation.
- ATR stop: stop at sweep extreme +/- 0.5*completed M5 ATR14 (Wilder-style EWM). Preserve requested 2.5–3.5 point risk cap; reject rather than widen.
- One-point sweep: minimum threshold 1 instead of 2.
- Structural/VWAP TP2: closest favorable prior confirmed opposing M1 swing or UTC-day typical-price VWAP +/- two volume-weighted standard deviations, only if 9–12 points from entry. Freeze before entry; reject otherwise.

Shared: UTC weekdays London and overlap sessions, mirrored shorts, 70% at +5, fee-aware CTC on runner, Delta 1.18 bps/side, 5-minute resting limit, 60-minute max hold. Raw print trade-through entry proxy; no queue/spread/latency/impact/funding. Stress fee reprices same exits. October and November previously used for research, not fresh validation. No deployment or change to existing branches.

Run from root:
```
pip install numpy pandas
python -m unittest discover -s research/jewel_five/session_variants -p 'test_*.py'
python research/jewel_five/direct_audit/download_inputs.py --out binance-data --month 2026-11
python research/jewel_five/session_variants/run.py --data binance-data --month 2026-11 --out jewel-variant-results
```
Repeat for 2026-10 using separate input directory.
