# JEWELS V3 — independent research engine

Goal: estimate whether a USD 10 XAUUSD move is reachable before a structural stop and a configurable intraday deadline. No daily profit guarantee. Existing simulation results are not evidence for V3.

## Architecture
- Independent package under v3/; no imports from legacy strategy.
- Market data: timestamped XAUUSD executable bid/ask, COMEX GC trades and depth updates, contract metadata. Track futures/spot basis, clock skew, sequence gaps and feed freshness. Never substitute tokenized gold for spot.
- Feature engine: confirmed structure, session levels, realized volatility, spread, signed trade volume, price-level delta, depth imbalance and replenishment. Missing depth is unknown, not zero.
- Regime engine: trend, balance, expansion, uncertain. Initially deterministic and auditable.
- Candidate state machines: sweep/reclaim, continuation, compression breakout. Require event ordering; expire stale candidates.
- Risk gate: structural invalidation, target clearance, spread and slippage budget, news blackout, daily risk budget. Fail closed when required inputs are absent.
- Probability model: initially uncalibrated; report no numeric probability until trained and validated on chronological holdouts.
- GPT: optional explanation of structured evidence, never sole execution authority.
- Replay: event-time processing, executable bid/ask, no future candles, realistic fills; report daily coverage, net points, drawdown, MAE/MFE and calibration.
- UI: chart overlays, footprint, depth heatmap, evidence and rejection reasons. Paper trading only initially.

## Milestones
1. Data contracts, validation and deterministic replay.
2. Structure and order-flow features with unit tests.
3. Candidate state machines and risk gates.
4. Walk-forward evaluation and ablation against simple baselines.
5. Dashboard and paper alerts.

Open dependencies: licensed GC tick/depth provider, broker spot feed, definition of session day, cost assumptions and risk limits. USD 10 target and 60-minute horizon are research defaults, not validated settings.

## Interrupted recording recovery (research only)

The ordinary audit and replay still reject an unexpected feed reset. To inspect
usable portions of a recording without treating it as continuous, run:

```sh
python v3/research_replay.py --db PATH_TO_RECORDING.sqlite --symbol XAUTUSD --tick TICK_SIZE --segments
```

Use the instrument's recorded tick size. The report keeps the original strict
audit, lists inclusive sequence ranges, and reports eligibility, readiness and
candidates for each reset-delimited segment. Each segment has independent
pipeline state and warm-up. A missing book/trade stream makes that segment
ineligible; any other global audit issue blocks recovery. Optional
`--cutoff` and `--cost-points` evaluate each segment independently and censor
unresolved outcomes at segment end. No pooled probability is computed.
The read-only transaction pins the same database snapshot for audit and replay.
Neither segment eligibility nor a successful probe establishes feed completeness
or authorizes execution.

New probe reports include successful socket connections, connected time within
the requested observation window, and buffered trades discarded on reset.
Reset journal markers also record discarded buffer counts. Historical reports
cannot retroactively establish the number of discarded trades or connection time.

## Historical/live candle bridge

The optional `runtime.py --historical-bootstrap` mode now pins the requested
REST candle boundary separately from the observation/acquisition timestamp.
On connection and reconnect, it seeds both 1m and 5m closed candles, but always
requires fresh order flow, depth and normal trade-profile warm-up.

The first partial live candle is never published as complete. The runtime
detects missing closed ranges between the retained candles and live candles,
requests those ranges through the existing public REST history loader in the
background, validates the entire requested range, and appends recovered bars
with source `historical_rest_repair` at receipt time. Later completed live bars
wait until the missing prefix is recovered, then are journaled in order.
Failed or incomplete requests leave gaps unresolved and retry; resets discard
pending repair state. No synthetic trades or candles are generated. Candle
continuity and freshness are reported separately from trade-profile readiness.

This is an opt-in research warm-up mechanism, not verification that the
exchange reports every trade. Existing recordings are unchanged.

## Fixed-policy walk-forward evaluation

Once enough market observations have been collected, run the offline engine with
a **predeclared** UTC epoch range, durations, tick size and round-trip cost:

```sh
python v3/walk_forward.py --db RECORDING.sqlite --symbol XAUTUSD --tick TICK_SIZE --start START_EPOCH --end END_EPOCH --train-seconds 14400 --test-seconds 7200 --cost-points COST_POINTS
```

Replace placeholders with the recorded instrument and the fixed research plan.
The example 4-hour development and 2-hour holdout windows are research settings
only, not a claim of adequate sample size. Both windows must be longer than the
evaluation horizon plus twice the maximum quote gap (default: 3600 + 2*5 seconds).

- Candidates are regenerated causally from a single read-only SQLite snapshot.
  Existing journaled candidates and simulated fills are not used as labels.
- Explicit feed resets divide the replay into independent segments. The strict
  audit is returned and any other global audit failure blocks evaluation.
- The development window rolls forward by the holdout duration. Test windows are
  disjoint. Candidates within the horizon/embargo of a boundary are purged;
  overlapping candidate windows are skipped across models.
- Quote outcomes use the first subsequent bid/ask and censor on stale quotes,
  gaps or unfinished paths. They never cross resets or fold boundaries.
- Reports include per-fold development and holdout metrics, per-model metrics,
  and pooled holdout-only results. Net points include bid/ask spread and the
  supplied additional round-trip cost. Drawdown and profit factor describe
  completed outcomes only; censored outcomes remain explicitly counted.
- Observation spans and incomplete folds are reported separately; spans do not
  establish feed completeness. No live probability is estimated.

This version does **not** fit or tune a model on development data. The default
deterministic strategy is held fixed, and costs are applied to simulated
outcomes, not to candidate generation. Model calibration, selection, baseline
comparisons and execution-depth validation remain separate research phases.

## Offline target-probability calibration

Add `--calibrate` to the fixed walk-forward command to fit an independent
per-model target frequency on each development fold, using a fixed uniform
Beta(1,1) prior: (completed targets + 1) / (completed paths + 2).
Forecasts are frozen before the holdout; even a completed development outcome
is not eligible if its full fixed evaluation window reaches the cutoff.
No model is selected or tuned by the holdout.

The estimand is target before stop or timeout, conditional on observable,
completed quote paths. Stop and timeout are non-target outcomes; censored
paths are unknown, never failures. Reports include explicit abstentions,
censor rates and worst-case all-attempt target-rate bounds. Defaults require
100 completed development outcomes **per model**, at most 10% censored
development paths, and at least 100 scored holdout forecasts across at least
3 distinct test folds for the pooled evidence gate. These are provisional
research thresholds, not proof of calibration or profitability. Set them
before evaluation using `--min-samples`, `--calibration-max-censor-rate` and
`--calibration-min-folds`.

Each holdout reports Brier score, logarithmic loss, ten fixed-width reliability
bins, expected calibration error, score coverage and a descriptive Wilson
interval (IID assumption only). The pooled development
target frequency is a simple comparison baseline; Brier skill is computed on
the same scored examples where both forecasts exist. Sparse models abstain
rather than silently borrowing the overall rate. Disjoint holdouts are
pooled without duplicate forecasts.

This is a simple frequency estimator, not a feature-conditioned or trained
trading model. Serial dependence, market regime changes, incomplete feeds,
execution depth, costs and censoring may materially affect the estimates.
Even if the sample gates pass, these are descriptive offline forecasts;
`live_probability` remains null and execution remains disabled. A separate
untouched validation dataset and forward paper tests are still required
before considering any live use.

## Offline strategy baselines and confirmation ablations

Run the same predeclared walk-forward settings with the comparison entry point:

```sh
python v3/ablation.py --db RECORDING.sqlite --symbol XAUTUSD --tick TICK_SIZE --start START_EPOCH --end END_EPOCH --train-seconds 14400 --test-seconds 7200 --cost-points COST_POINTS
```

The seven predeclared policies are:

| Policy | Difference |
|---|---|
| full | Unchanged deterministic strategy |
| no_orderflow_confirmation | Remove directional delta and stacked-imbalance checks; keep absorption for sweep reversals |
| no_liquidity_confirmation | Remove the directional depth-imbalance check; keep fresh depth |
| no_higher_alignment | Remove higher-timeframe directional agreement; keep ready higher structure and the lower-timeframe break |
| no_auction_location | Remove entry-location checks; keep a valid auction value area |
| structure_break_baseline | Follow the latest recent lower-timeframe break aligned with its bias |
| regime_trend_baseline | Follow a classified trend once per closed one-minute bar |

The baseline policies ignore other directional confirmations, but use the same
data-readiness, valid quote/spread, order-flow coverage, valid auction context
and fresh-liquidity requirements. The normal runtime and signal selector do not
offer an ablation switch; all comparison candidates are offline research only.

All policies use the same pinned read-only journal snapshot, reset boundaries,
cadence, historical observation times, fixed development/holdout windows,
target/stop settings, horizon, additional round-trip costs and sample minimum.
Each policy independently deduplicates its own candidates and enforces the
same non-overlap and fold-boundary embargo. The report includes per-policy
holdout metrics, per-fold differences versus the full policy, and overlap of
observation-time/direction opportunities before the embargo.

Differences are variant minus full, on independently selected (not paired)
trade paths. They are descriptive comparisons, not causal proof or statistical
significance. A policy that generates fewer or no outcomes is not assigned a
zero return or target rate. Do not select a policy on these holdouts and then
treat the same holdouts as independent validation; use a separate untouched
dataset for any subsequent selection. Live probability and execution remain
disabled.

## Market-regime and volatility attribution

The existing `walk_forward.py` and `ablation.py` reports now include
`regime_performance` in each development/holdout window and in pooled
**holdout-only** performance. Each replayed candidate carries the directional
regime and volatility state observed at its own signal timestamp, with the
latest closed one-minute bar timestamp. Later outcome prices cannot change
that context. Missing, stale or unclassifiable history is explicitly unknown.

Report dimensions are directional regime (bullish trend, bearish trend,
balanced, transition, choppy, unknown), volatility (normal, compression,
expansion, unknown), their joint buckets, and model-by-regime/model-by-volatility.
Each includes candidate opportunities, boundary purges, skipped overlaps,
completed and censored outcomes, target rate, cost-adjusted net points,
drawdown, MAE/MFE and the existing per-bucket completed-sample minimum.
Empty completed samples retain null rates and returns.

Attribution includes counts of sampled replay snapshots in each regime,
including closed-bar classifications available during the trade-profile
warm-up. Snapshot counts measure observations at the replay cadence, not
elapsed market time or verified feed completeness. Missing snapshot tracking
is reported as unavailable. Pooled counts exclude development windows.
The ablation report also includes descriptive holdout differences by regime
and volatility versus the full policy, not paired trade comparisons.

These are descriptive subgroup diagnostics, not an optimization or a
regime-specific probability model. Sparse groups must not be interpreted as
proven performance, and any strategy selection based on these reports
requires a separate untouched evaluation. Live probability and execution
remain disabled.
