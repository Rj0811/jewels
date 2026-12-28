# Five-point opportunity research

A standalone research experiment, not a new live trading strategy. It fixes the
research-session boundary and higher-timeframe context, then tests a simple
fixed-point objective against clock and directional benchmarks. Original replay,
exit research, and Delta production code are unchanged.

## November run

From the repository root on Windows PowerShell, after pulling the Binance branch:

```powershell
git switch jewels-v3-binance-research
git pull
.\.jewels-venv\Scripts\python.exe -u v3/binance_five_point_research.py --root binance-data --symbol XAUUSDT --start 2026-11-01 --end 2026-11-30 --calendar v3/gold_calendar_nov2026.json --out binance-five-point-nov2026.json
```

The defaults are: raw trades, 5-point gross target, 5-point fixed benchmark stop,
0.20 base / 0.40 stress round-trip cost, 60-minute horizon, 1-minute probe grid,
250 ms entry latency, 5-second maximum entry wait. A faster preliminary run can
use `--probe-minutes 5` (misses non-grid setups). Use a new output name for each run.
No depth files or previous replay report are required. Trade and 1m kline archives
with matching published CHECKSUM files are mandatory for every active UTC slice.
No implicit fallback from raw to aggregate trades. Use `--tape-kind aggTrades`
explicitly if necessary. Windows may need IANA time zone data (`pip install tzdata`)
if its Python environment does not have America/New_York zoneinfo available.

The gold session trade date is the New York date of close: previous day 18:00
to trade date 17:00 ET, Monday through Friday. DST is handled by IANA timezone
conversion; closed holidays and earlier closes require explicit calendar overrides.
The supplied November proxy uses the previously researched holiday schedule;
it is **not** a verified Binance/Delta operating calendar. If omitted, normal hours
only are used and this is recorded. Holidays are not inferred from prices.
Optional `--warmup-start` loads earlier sessions without scoring them, within the
calendar's declared coverage. Without warmup, initial unknown HTF bias is reported.
The first partial session option is for archive smoke tests only.

## What changed

- Join actual trade and candle slices across UTC midnight inside one session.
- Use only reconciled active-session minutes. Scheduled closures do not reset
  15m/1h context; ordinary unexpected gaps do. Higher structure uses ordinal
  trading bars (no fabricated prices or wall-clock bars), returns real timestamps.
  Incomplete higher UTC buckets are not used. 1m/5m structures restart each session.
- Previous valid session range becomes available only once its complete session
  has closed. A partial or unreconciled session cannot supply a confirmed range.
- Stop opening new probes if the full predeclared horizon does not fit before close.
- Five-point target first passage is measured on actual trade prints, not candle
  highs or an earlier 2R exit. Minute extrema only accelerate non-crossing paths;
  crossing order is resolved by prints. Censor missing/stale paths.
- Evaluate every policy at the same minute grid; one position per policy per
  session. Direction probes overlap before scheduling; they are research labels.

## Eight policies

| Policy | Research rule |
|---|---|
| clock_long / clock_short | Always one direction at each clock probe, same fixed stop/target; independent benchmarks |
| bias_15m | Follow known 15m structure bias, fixed stop and target |
| legacy_delta | Original OHLC scanner (continuous session context), signed delta, fixed stop and target |
| legacy_delta_structural | Same legacy signal, original structural stop and fixed target |
| two_setup_fixed | New two-setup scanner, fixed stop and target |
| two_setup_structural | Same scanner, structural invalidation stop |
| two_setup_delta | Same structural scanner plus signed aggressor delta |

The two new hypotheses deliberately use only fresh 1m FVG rejection following
a recent displaced 5m structure break:
1. Continuation: 1h/15m/5m/1m directional agreement plus displaced 5m BOS.
2. Reversal: first reclaim sweep of the previous complete session's high/low,
   followed by displaced 5m MSS and fresh 1m FVG rejection.

The reversal records higher bias but does not force it to match the new reversal.
Both hypotheses have conservative, fixed rules; strict criteria may generate few
or even zero signals. This is a result to record, not a reason to loosen rules
after seeing the sample. Legacy comparisons here are not exact reproductions of
the original UTC-day, fixed-2R replay.

## Read the report

`summary[policy].metrics` includes completed, win rate, true fixed target hit rate,
net points, PF, mean R, chronological drawdown, and stress metrics.
`opportunities` counts independent fixed-stop direction probes that reached the
target before stop/horizon, matching directional signals, matching target outcomes,
and scheduled matching target outcomes. These are not unique market swings, and
both directions may reach their targets from different probes. The per-probe
ledger includes entry reason, bias, candidates, outcomes, and scheduling decisions.
`readiness` tracks known/unknown higher-timeframe bias over the probe grid.

All figures are per initial unit, not equal-risk capital sizing. Structural stops
may differ in distance; recorded trades are references rather than guaranteed fills.
No new policy is promoted automatically. November is exploratory development data;
test any predeclared rules and costs on separate untouched chronological data.
