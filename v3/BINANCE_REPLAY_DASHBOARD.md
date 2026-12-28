# Binance replay inspector

A separate, read-only research dashboard. It does not start recording, paper trading,
or live execution and does not change the production Delta dashboard or signal rules.

## Run locally (Windows PowerShell)

From the repository root on the Binance research branch, with the same archived ZIPs
and CHECKSUM files used for the replay:

```powershell
git switch jewels-v3-binance-research
git pull
.\.jewels-venv\Scripts\python.exe v3/binance_dashboard.py --root binance-data --report binance-replay.json --port 8766
```

Substitute the actual archive root and report filename, e.g. the five-day JSON report.
Repeat `--report <filename>` to inspect several reports in one session. Use the matching
version of the replay code; stale reports are rejected instead of silently reinterpreted.

Open http://127.0.0.1:8766 in your browser. Stop with Ctrl+C. No extra Python or browser
dependencies are required. The server binds only to loopback. On a remote VM, use SSH
port forwarding (`ssh -L 8766:127.0.0.1:8766 user@vm`) rather than exposing the port publicly.

## Review workflow

1. Pick the report, UTC trading date, and policy (control, delta, depth, delta_depth,
   or stacked_delta_depth). Display times default to IST; the date selector always
   refers to the archive's UTC day.
2. Filter admitted/rejected candidates, outcomes, and model/zone. Summary cards are
   policy-level metrics, not the filtered candidate list. Each row shows the independent
   reference outcome, even for rejected candidates; those outcomes may overlap.
3. Select a row. On the first selection for each date, source archives and published
   checksums are verified against the report, the candles/trades reconciled, and all
   structural candidates regenerated. This may take tens of seconds. One loaded day is
   cached in memory. The selected candidate's evidence and reference outcome must match
   the original report exactly or the inspector refuses to display its path.
4. Start at signal, play, step to the next observed bucket, scrub, or jump to end.
   The chart shows 30 minutes of closed 1m candles before the signal and partial 1m
   candles constructed from archived trades after it. Print buckets are 1s for typical
   horizons, larger for long horizons; they appear only at their last observed timestamp.
   No synthetic prices are filled through gaps. Replay ends at the modeled exit or
   horizon; censored paths stop at the trusted prefix. Same-millisecond prints after a
   stop/target crossing are not included. The table reveals stored outcomes by design;
   the selected trade's outcome panel is hidden until the end unless explicitly revealed.
5. Inspect structural zone/break/raid, higher-timeframe biases, regime, entry latency,
   stop anchor, actual 2R target (distinct from the structural liquidity pool), cost,
   MFE/MAE, and the reference exit. MFE/MAE follow the original replay and exclude the
   crossing print, not an independently recalculated excursion.
6. Compare the exact eligibility reason and final scheduling disposition across all
   five policies. Examine pre-signal delta, footprint, UTC session CVD, and cumulative
   depth bands with their timestamp and freshness. Check loss, missed opportunity,
   overlap, censoring, or timeout without changing rules.

## Limitations

This dashboard is for Binance historical research, not proof of Delta XAUTUSD fills.
Raw/aggregate prints are reference prices, not executable bid/ask quotes; depth is
cumulative percentage bands, not price-level L2. Cost is modeled; funding, actual
slippage and queue priority are absent. No ML training, optimization, policy promotion,
or trading authorization occurs. Use separate development and untouched holdout samples
before any rule change. A five-day positive result does not establish live profitability.

## Exit research extension

The inspector also supports verified post-stop continuation and independent
exit-policy comparisons. For the full month with rescheduled admissions and
matched original-entry comparisons, see [Binance adaptive exit research](BINANCE_EXIT_RESEARCH.md).
