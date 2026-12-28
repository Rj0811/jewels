# Binance adaptive exit research

Independent research on the verified original Binance replay. No live order logic,
runtime defaults, entry rules, production branch or replay revision changes.

## Run November on Windows

Use the original November Binance ZIPs and published CHECKSUM files, and the original
`binance-replay-nov2026.json` ledger. The tool refuses to substitute another tape or
regenerate with a different revision. From the repository root:

```powershell
git switch jewels-v3-binance-research
git pull
.\.jewels-venv\Scripts\python.exe -u v3/binance_exit_research.py --root binance-data --report binance-replay-nov2026.json --entry-policy delta --entry-policy control --out binance-exit-nov2026.json
```

Replace paths if your inputs are elsewhere. By default only the delta entry gate is
evaluated; repeat `--entry-policy` for any of the five original gates. Using all five
requires more report analysis, but candidate paths are shared. The command verifies
the source archive hashes, candle reconciliation, all regenerated candidates, every
stored evidence record, reference outcome and baseline schedule before writing results.
It processes one archive day at a time. Missing/mismatched archives fail closed;
the original report alone cannot simulate alternative paths. Output must be new.
The report can be large and the full month may take substantial time.

## Frozen experimental rules

| Policy | Rule |
|---|---|
| fixed_2r | Original baseline, exactly reproduced |
| partial_1r_2r | 50% at 1R, remaining original SL and 2R target |
| partial_1r_be_2r | 50% at 1R, remaining SL at entry and 2R target |
| partial_1r_trail_2r | 50% at 1R, remaining one-R print-based ratchet and 2R target |
| partial_1r_swing_2r | 50% at 1R, remaining SL at entry then ratchet beyond confirmed post-entry 3-bar 1m swings, target 2R |
| liquidity_target | Nearest recorded structural target, original SL; skip if missing, wrong side or too close to cover base cost |
| atr_floor_2r | Widen structural SL only if less than 1× simple ATR14 of pre-signal closed 1m candles; tick rounding outward, adjusted 2R target |

For all rules the same original reference entry and latency apply. No rescues of
originally skipped entries. ATR requires 15 contiguous reconciled minutes ending
at trigger, and swings require three reconciled minutes opening after entry.
Swing confirmation must precede the print at which its new stop can act.
Partial/trailing changes never retroactively affect earlier prints. A print crossing
both partial and final limit fills the two modeled legs at their respective limits.
Stops use actual crossing prints, not guaranteed stop prices. The final exit price
for a partial policy is the quantity-weighted leg price (not the last print).

Entry-price breakeven is **before costs**, not guaranteed net breakeven. The base
round-trip cost is prorated by quantity and charged once per full initial unit;
stress reprices exactly those paths and admissions. This does not model per-ticket
fees, funding, exit latency, quote spread, queue priority or actual execution.
Censored trades remain unscored, even if half had already been realized.
PnL is normalized to one unit; the wider stop does not resize capital exposure.

## Read the results

- `summary[entry_policy][exit_policy].rescheduled`: entire date-ordered schedule
  with one position at a time, including base/stress net, mean R, PF and drawdown.
  Earlier exits may permit new entries; later exits may block them. UTC days reset.
- `paired`: same original admitted cohort; compare only the common completed
  candidates, explicitly report excluded statuses and count. Counterfactual paths
  can overlap, so this is not portfolio P&L.
- `groups`: rescheduled metrics by strategy, zone, regime, side, fixed 4h UTC
  signal window, and adjusted stop-distance bucket.
- `post_stop`: original admitted stop-outs observed after the actual crossing
  print through the original horizon; target and entry recovery counts and unknown
  criteria. A recovery is not an alternative trade profit or re-entry recommendation.
- `days[].rows[]`: original candidate ID, seven outcomes where entry-eligible,
  weighted legs, stop changes and post-stop evidence. Per-day admission decisions
  are under `days[].policies[entry_policy][exit_policy]`.
- In the existing replay dashboard, select a candidate and use **Continue after
  stop** to inspect verified subsequent price prints. Original exit remains marked.
  **Reveal final outcome** explicitly reveals the exit-policy comparison and leg
  traces; otherwise they remain hidden until the original evaluation horizon.
  The dashboard shows independent candidate comparisons; aggregate rescheduling
  is computed by this CLI.

Run the dashboard as before:

```powershell
.\.jewels-venv\Scripts\python.exe v3/binance_dashboard.py --root binance-data --report binance-replay-nov2026.json --port 8766
```

Open http://127.0.0.1:8766. Report JSON inputs are not modified.

November has already been inspected, so these are exploration results, not untouched
holdout results. No automatic optimization or live promotion takes place. The next
phase is freezing promising definitions and testing untouched chronological data
with consistent costs, contract and venue.
