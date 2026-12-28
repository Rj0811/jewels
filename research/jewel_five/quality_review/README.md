# JEWEL V2 quality and cost audit
November 2026 only. This independent research module leaves V2 unchanged.
Replays all candidate opportunities from the locked V2 liquidity sweep + displacement + structure-break signal using raw trade ID order. UTC weekdays, 60-minute maximum holding, one position, fixed 5-point stop. Target touch assumes fill and next-open entry is idealized. All costs hypothetical, not verified fees; no queue, spread model, funding or market impact.

15 finite variants: body strength (0.8–1.5, 1.5–2.5, >=2.5 prior ATR), wick quality, breakout penetration, prior regime (existing classifier, shifted one bar), trend alignment, combinations, and unfiltered 7.5/10-point targets. Baseline + five predeclared controls and diagnostic winner reported for Nov 22–30. Development screen requires >=20 trades and positive net expectancy at 2 bps each side in BOTH Nov 1–14 and Nov 15–21; zero eligible. November already used in earlier research; no fresh holdout, no promotion.

Raw coverage: 23,287,487 prints over all 16,195 required candidate minutes. In Nov 22–30:
| Variant | Trades | Gross pts | Net pts at 2 bps/side | Net win% |
|---|---:|---:|---:|---:|
| V2 5pt | 101 | 71.10 | -74.919 | 56.44 |
| 1.5–2.5 ATR displacement | 35 | 46.11 | -4.567 | 62.86 |
| Prior range only | 63 | 54.50 | -36.489 | 57.14 |
| Exclude prior range | 44 | 17.99 | -45.715 | 54.55 |
| All 7.5pt target | 91 | 4.85 | -126.660 | 39.56 |
| All 10pt target | 86 | 33.25 | -91.032 | 36.05 |

Strong-body filter was negative in both development periods; its late-Nov improvement is not proof. Descriptive attribution of all 356 baseline trades shows prior breakout 27 trades with +0.8679 net points/trade vs prior range 179 trades with -1.5464; prior breakout sample too small and discovery candidate negative. Net break-even all-in cost per side in final period: V2 0.9738 bps, strong-body 1.8198 bps. At 1 bps/side strong-body +20.772 points for final period, but still negative on both preceding periods. Larger targets did not solve the issue. No live deployment.

Run from repository root:
```
python -m pip install numpy pandas
python -m unittest discover -s research/jewel_five/quality_review -p 'test_*.py'
python research/jewel_five/download.py --out binance-nov2026
python research/jewel_five/quality_review/run.py --data binance-nov2026 --out jewel-quality-results
```
