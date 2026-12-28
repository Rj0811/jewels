# User London sweep + order-flow strategy trial
Separate from V2. Fixed first implementation of the user-supplied rules. UTC entry windows 07:00–10:30, 13:00–17:00, weekdays. Asia range 00:00–07:00, previous calendar day high/low, prior confirmed two-sided M1 swing. Long above completed M15 EMA50, short below. M1 wick breaches eligible level by >=2 points, reclaim within sweep candle + next two candles. Taker delta flips positive vs prior candle (negative for short), or following candle directional taker share >58%. Confirmation requires reclaim + order-flow observed and EMA alignment. Priority Asia > previous day > swing when multiple levels qualify. Enter resting sweep-candle midpoint limit (tick-rounded, nonmarketable at signal close), next minute onward, cancel after 5 minutes or session end. Only one pending/open position. Fill requires raw trade strictly through limit, not touch. Stop 3 points, 70% at +5 points, remaining 30% fee-aware entry breakeven or +10. Symmetric shorts. Max hold 60 minutes from fill (unprovided by user, retained from prior research). Stop at first observed crossing print; targets assumed filled at price. Fee 1.18 bps/side, including GST, stress fees keep original CTC decision fixed. No funding, spread, queue or impact. Actual Delta not tested.

The first preset uses M1, midpoint, fixed stop/target, strict EMA side. NOT yet implemented: alternative M5 sweep, M1 FVG entry, adaptive ATR stop, opposing swing/VWAP target, discretionary uptrend exception, true CVD divergence/order book absorption. Taker imbalance is a proxy. October and November already inspected in prior strategy research, so this is descriptive, not new independent validation.

Run from repo root:
```
pip install numpy pandas
python -m unittest discover -s research/jewel_five/session_sweep -p 'test_*.py'
python research/jewel_five/direct_audit/download_inputs.py --out binance-data --month 2026-11
python research/jewel_five/session_sweep/run.py --data binance-data --month 2026-11 --out jewel-session-results
```
Repeat with October and a separate data directory. Production and earlier research are unchanged.
