# November missed opportunity audit (V2)
Original scanner found in branch `jewels-v3-binance-research`, file `v3/historical_missed_opportunities.py`. Original campaign CLI requires its own frozen prior reports and excludes sealed holdout, so this adapter calls its unchanged `alternatives` function and original `historical_strategy.scan` directly for our distinct V2 November retrospective. It does not attest or modify the original campaign or its holdout.
Run from repository root:
```bash
git fetch origin jewels-v3-binance-research
git worktree add --detach ../jewel-original origin/jewels-v3-binance-research
python -m pip install numpy pandas
python research/jewel_five/download.py --out binance-nov2026
(cd ../jewel-original/v3 && python -m unittest -q test_historical_missed_opportunities)
python -m unittest discover -s research/jewel_five/missed_opportunities -p 'test_*.py'
python research/jewel_five/missed_opportunities/run.py --data binance-nov2026 --original-dir ../jewel-original/v3 --out jewel-missed-results
```
Adapter verifies 18 original Git blob hashes against the source manifest, so changes to upstream source fail verification. Tests: original 14/14, adapter 3/3.
30,240 weekday bars, 29,940 eligible signal minutes after excluding windows spanning fold/weekend boundaries. 59,880 hypothetical side labels, next open, +5/-5 fixed stop, 60min timeout; conservative OHLC stop-first, assumed 2bps costs each side. Overlapping labels are independent what-if outcomes, NOT tradable profit or proof of actionable opportunities. V2 566 prospective signals (356 actual minute replay, 210 blocked overlap; 98 target, 101 stop, 11 timeout). 58,748 no-signal directional labels, 27,014 target hits (45.98%); 566 opposite-signal labels. Gate breakdown uses first failed V2 prerequisite in logical order, not a causal attribution.
Original catalog 4,676 cases (4,579 unique minute/direction); 2,103 target hits after dedup. Original native 3,436 model candidates (2,543 unique minute/direction). Range sweep reclaim, displaced range break and trend pullback reclaim all negative average net. Original-native zones not having same-side V2 signal all negative average net (FVG/IFVG/BPR/OB/breaker). One-position schedules adding each alternative with priority for existing V2 signal at same minute: all worsened mean net in Nov 22–30. No promotion. All retrospective OHLC; no raw trade tape audit of these new missed labels, no fees verification, order queue, latency, funding or impact.
