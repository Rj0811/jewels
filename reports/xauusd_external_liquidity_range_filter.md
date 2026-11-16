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
