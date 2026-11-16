# XAUUSD External Liquidity + Range Filter Backtest

**Research only. No strategy is approved for live execution.**

- Dataset: 2026-05-17T22:01:00+00:00 to 2026-11-15T23:59:00+00:00
- OOS starts: 2026-09-22T01:21:00+00:00
- Baseline candidates: 215
- Previous-day external candidates: 0
- Confirmed 1h swing candidates: 2
- Any external candidates: 2

All variants retain the same entry, stop, target, time-stop, single-position and stop-first OHLC assumptions.
Costs shown are 0 and 0.63 points; 0.63 is a sensitivity case, not historical spread data.

## Out-of-sample results

| Variant | Target | Cost | Trades | Win % | PF | Expectancy R | Max DD R | Trades/day |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| baseline | 5 | 0.0 | 69 | 43.48 | 0.840 | -0.1050 | 12.745 | 1.255 |
| baseline | 10 | 0.0 | 69 | 26.09 | 0.742 | -0.1959 | 17.855 | 1.255 |
| baseline_adx_ge_18 | 5 | 0.0 | 59 | 44.07 | 0.865 | -0.0700 | 8.986 | 1.073 |
| baseline_adx_ge_18 | 10 | 0.0 | 59 | 25.42 | 0.733 | -0.1775 | 13.984 | 1.073 |
| baseline_efficiency_ge_0_20 | 5 | 0.0 | 50 | 38.00 | 0.651 | -0.2124 | 12.273 | 0.909 |
| baseline_efficiency_ge_0_20 | 10 | 0.0 | 50 | 26.00 | 0.715 | -0.1513 | 13.382 | 0.909 |
| baseline_atr_ratio_ge_0_70 | 5 | 0.0 | 68 | 42.65 | 0.812 | -0.1243 | 12.843 | 1.236 |
| baseline_atr_ratio_ge_0_70 | 10 | 0.0 | 68 | 25.00 | 0.700 | -0.2342 | 20.266 | 1.236 |
| baseline_combined_trend_regime | 5 | 0.0 | 42 | 40.48 | 0.723 | -0.1492 | 7.307 | 0.764 |
| baseline_combined_trend_regime | 10 | 0.0 | 42 | 26.19 | 0.716 | -0.1157 | 9.984 | 0.764 |
| previous_day_external | 5 | 0.0 | 0 | 0.00 | 0.000 | 0.0000 | 0.000 | 0.000 |
| previous_day_external | 10 | 0.0 | 0 | 0.00 | 0.000 | 0.0000 | 0.000 | 0.000 |
| confirmed_1h_swing_external | 5 | 0.0 | 0 | 0.00 | 0.000 | 0.0000 | 0.000 | 0.000 |
| confirmed_1h_swing_external | 10 | 0.0 | 0 | 0.00 | 0.000 | 0.0000 | 0.000 | 0.000 |
| any_external | 5 | 0.0 | 0 | 0.00 | 0.000 | 0.0000 | 0.000 | 0.000 |
| any_external | 10 | 0.0 | 0 | 0.00 | 0.000 | 0.0000 | 0.000 | 0.000 |
| external_adx_ge_18 | 5 | 0.0 | 0 | 0.00 | 0.000 | 0.0000 | 0.000 | 0.000 |
| external_adx_ge_18 | 10 | 0.0 | 0 | 0.00 | 0.000 | 0.0000 | 0.000 | 0.000 |
| external_efficiency_ge_0_20 | 5 | 0.0 | 0 | 0.00 | 0.000 | 0.0000 | 0.000 | 0.000 |
| external_efficiency_ge_0_20 | 10 | 0.0 | 0 | 0.00 | 0.000 | 0.0000 | 0.000 | 0.000 |
| external_atr_ratio_ge_0_70 | 5 | 0.0 | 0 | 0.00 | 0.000 | 0.0000 | 0.000 | 0.000 |
| external_atr_ratio_ge_0_70 | 10 | 0.0 | 0 | 0.00 | 0.000 | 0.0000 | 0.000 | 0.000 |
| external_combined_trend_regime | 5 | 0.0 | 0 | 0.00 | 0.000 | 0.0000 | 0.000 | 0.000 |
| external_combined_trend_regime | 10 | 0.0 | 0 | 0.00 | 0.000 | 0.0000 | 0.000 | 0.000 |

## Cost sensitivity (0.63 points)

| Variant | Target | Trades | PF | Expectancy R | Max DD R |
|---|---:|---:|---:|---:|---:|
| baseline | 5 | 69 | 0.645 | -0.2668 | 20.998 |
| baseline | 10 | 69 | 0.612 | -0.3576 | 28.600 |
| baseline_adx_ge_18 | 5 | 59 | 0.664 | -0.2391 | 16.162 |
| baseline_adx_ge_18 | 10 | 59 | 0.605 | -0.3466 | 23.220 |
| baseline_efficiency_ge_0_20 | 5 | 50 | 0.502 | -0.3724 | 19.856 |
| baseline_efficiency_ge_0_20 | 10 | 50 | 0.594 | -0.3113 | 18.268 |
| baseline_atr_ratio_ge_0_70 | 5 | 68 | 0.624 | -0.2862 | 22.052 |
| baseline_atr_ratio_ge_0_70 | 10 | 68 | 0.578 | -0.3961 | 30.859 |
| baseline_combined_trend_regime | 5 | 42 | 0.557 | -0.3151 | 13.935 |
| baseline_combined_trend_regime | 10 | 42 | 0.595 | -0.2816 | 13.380 |
| previous_day_external | 5 | 0 | 0.000 | 0.0000 | 0.000 |
| previous_day_external | 10 | 0 | 0.000 | 0.0000 | 0.000 |
| confirmed_1h_swing_external | 5 | 0 | 0.000 | 0.0000 | 0.000 |
| confirmed_1h_swing_external | 10 | 0 | 0.000 | 0.0000 | 0.000 |
| any_external | 5 | 0 | 0.000 | 0.0000 | 0.000 |
| any_external | 10 | 0 | 0.000 | 0.0000 | 0.000 |
| external_adx_ge_18 | 5 | 0 | 0.000 | 0.0000 | 0.000 |
| external_adx_ge_18 | 10 | 0 | 0.000 | 0.0000 | 0.000 |
| external_efficiency_ge_0_20 | 5 | 0 | 0.000 | 0.0000 | 0.000 |
| external_efficiency_ge_0_20 | 10 | 0 | 0.000 | 0.0000 | 0.000 |
| external_atr_ratio_ge_0_70 | 5 | 0 | 0.000 | 0.0000 | 0.000 |
| external_atr_ratio_ge_0_70 | 10 | 0 | 0.000 | 0.0000 | 0.000 |
| external_combined_trend_regime | 5 | 0 | 0.000 | 0.0000 | 0.000 |
| external_combined_trend_regime | 10 | 0 | 0.000 | 0.0000 | 0.000 |

## Definitions and caveats

- **previous_day:** Prior available UTC trading-day high/low; sweep and close back inside.
- **hourly_swing:** Unique 2-left/2-right 1h pivot, available only after both right-hand bars close, max age five days.
- **adx:** 1h ADX(14), range veto threshold 18.
- **efficiency:** 10-bar 1h close displacement divided by total absolute close path; range veto below 0.20.
- **atr_ratio:** Current 1h ATR(14) divided by median of latest 50 ATR(14) values; compression veto below 0.70.
- **execution:** Inherited unchanged from run_xauusd_sweep_scalp_backtest.py; next 1m open, fixed 5/10 points, sweep-extreme stop, 240m timeout, one position, stop-first ambiguity.
- **costs:** 0 and 0.63 points sensitivity only; 0.63 is not a historical average spread.

OHLC-only data cannot model historical bid/ask, commissions, swap, latency, or intrabar ordering beyond the conservative stop-first rule. Thresholds are exploratory and require independent forward validation.
