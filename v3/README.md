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
Failed or incomplete requests retry by timeframe. In recording-only mode,
after three failed repair attempts for an interval, if actual completed live
bars are queued, the recorder can resume at the earliest such bar, leaving
the gap visible in the journal. The structure engine rebuilds from the last
contiguous closed suffix, never bridges a gap, and requires its normal pivot
warmup; regime classification still requires 61 contiguous 1m closed candles.
Both full-deque continuity and contiguous-suffix counts are reported. No
synthetic trades, midpoint candles or fabricated zero-volume candles enter
traded OHLC. The supervised paper path retains the strict repair behavior.
Resets discard pending repair state. Candle continuity and freshness remain
separate from trade-profile readiness.

The bootstrap fetch has a six-second wait budget before connecting. A failed
fetch in recording-only mode falls back to ordinary live candle warmup and
tries a fresh bootstrap on the next connection; it can still repair gaps
between recorded live bars. Paper bootstrap failures remain fail-closed.
This does not reconstruct prehistory after the fallback or eliminate the
15-minute trade-profile warmup. REST and socket close/open can extend the
total recovery time. The WebSocket uses 5s ping interval/timeout and separate
8s monotonic watchdogs for all messages and validated book receipts, including
when trades or control messages continue. Book exchange times older than 5s
are rejected; quiet trades alone never cause a disconnect. INFO logs record
connection, stall reason, recovery-to-first-valid-book time, bootstrap, repair
and readiness changes in the existing recording log. These are detection
budgets, not a guaranteed recovery SLA.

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

## Depth-aware offline paper validation

Run the existing paper risk/position/fill engine forwards over a fixed,
audited market recording without writing to that recording or submitting
orders:

```sh
python v3/paper_replay.py --db RECORDING.sqlite --symbol XAUTUSD --tick TICK_SIZE --config PAPER_CONFIG.json --start START_EPOCH --end END_EPOCH --target TARGET_POINTS --stop STOP_POINTS
```

Use explicit simulated account and verified instrument assumptions in the
JSON file. Required numeric keys are `equity`, `point_value`, `quantity_step`,
`min_quantity`, `max_quantity`, and `cost_per_unit` (round-trip additional
cost per unit in account settlement currency). Optional `limits` is an object
using the existing paper risk-limit fields. For dynamic linear fees, specify
`linear_fee_rate` and explicitly set `verified_linear_quote_settlement` true
only after verifying linear payoff and matching quote/settlement currency.
Optional `slippage_points` is additional modeled cost for the dynamic fee
case. Funding, taxes, and other charges are not automatically modeled.
The target/stop/static cost combination must pass the existing minimum net
reward/risk of 2; incompatible inputs fail before simulation.

The fixed UTC range is inclusive at start and exclusive at end. Earlier
market events may warm up the causal pipeline, but cannot create entries
before start. Recorded candidates, risk decisions, paper fills, and balances
are ignored. The actual existing Paper engine sizes entries and enforces
daily loss/profit locks, trade/streak limits, cooldown, quantity steps, and
single-position limits. Each regenerated setup can queue once, uses a later
fresh depth snapshot after the configured entry latency, rechecks risk at
that quote, and rejects insufficient depth at the approved entry. Exits use
the existing latched stop/target/3600-second timeout, exit latency and partial
depth fills. Simulated events live only in an isolated in-memory journal.

An unexpected feed reset while flat cancels pending entry and clears feature
warm-up. A stale book or gap while flat does likewise. An open position at a
reset or excessive book gap stops validation, reports unresolved exposure,
and does not invent a closing price. Positions open at the exclusive end are
also unresolved. The strict global audit is retained; other audit failures
reject the run. A completed validation means no unresolved exposure, not
verified market completeness, profitability or sufficient evidence.

Reports include simulated fills, risk-denial reasons, pending/unresolved
positions, completed-position net points and costs, closed-equity drawdown,
and UTC daily results including observed-book days without exits. Closed
equity counts only fully closed positions; open/partial exit legs are
reported separately, never marked to a fabricated price. The day objective
uses the existing paper risk limits; observed-book days can be partial and
are not proof of full session coverage. The provisional completed-position
sample minimum defaults to 100. Displayed depth is a snapshot fill model,
not verified queue priority, executable broker inventory, or live liquidity.
No live order endpoints are used.

## Read-only research dashboard

From the repository root, start the local API with a journal and optionally
the JSON reports saved from the existing audit, walk-forward (including
optional calibration), ablation and paper-replay commands:

```sh
python v3/api.py --db RECORDING.sqlite --symbol XAUTUSD --port 8765 --audit-report audit.json --walk-forward-report walk.json --ablation-report ablation.json --paper-report paper.json
```

Open http://127.0.0.1:8765 in your browser. All four report arguments are
optional; absent, rejected or malformed reports are shown independently
instead of substituting fictitious results. Save command stdout as JSON,
not console screenshots or mixed logs. Use **Reload reports** after replacing
a report. Each file must match the selected symbol and is limited to 64 MiB.
The HTTP client cannot supply arbitrary report paths.

The Market & Paper Ledger view polls a pinned, read-only journal snapshot
every three seconds, isolates market data after the last feed reset, labels
stale records, and recovers persistent paper positions across resets. Enter
the verified instrument tick size to show the sampled auction profile.
Charts display bounded samples, not complete market history; the archived
overlays use the recorded market time. Paper exits are recorded simulations,
not exchange fills. Offline Research shows the saved evaluation results
separately, including calibration, sample gates, descriptive policy
comparisons, regime attribution and unresolved paper exposure.

The dashboard serves local assets only, binds to loopback, does not modify
the journal or generate research reports on request, and does not activate
execution or live probabilities. Report eligibility is not proof of
recording completeness or strategy profitability.

## Automated research bundle

Run the audit, calibrated walk-forward, baseline/ablation and depth-paper
validation in one command. Supply a fixed UTC epoch interval, actual instrument
tick size and explicit simulated account/contract assumptions (the same JSON
configuration used by paper_replay.py). Choose train/test windows that exceed
the research horizon plus twice the maximum quote gap. Do not tune these
settings on the holdout results.

```sh
python v3/research_runner.py --db RECORDING.sqlite --out reports-run-001 --symbol XAUTUSD --tick TICK_SIZE --config PAPER_CONFIG.json --start START_EPOCH --end END_EPOCH --train-seconds TRAIN_SECONDS --test-seconds TEST_SECONDS --cost-points COST_POINTS --target TARGET_POINTS --stop STOP_POINTS
```

The walk-forward horizon defaults to 3600 seconds; paper validation retains the
existing fixed 3600-second timeout. Walk-forward additional cost points and
paper account costs are separate explicit assumptions. The existing sample
minimums, calibration censor/holdout gates and paper risk engine remain in
force. See `--help` for the other settings.

The output directory must not already exist (its parent must exist). Each
stage reads the same temporary SQLite backup, including committed WAL rows,
so a running recorder cannot change the input between evaluations. The copy
requires temporary disk space approximately the size of the journal and is
removed when the runner leaves its snapshot context. The original journal
is never updated. This runner invokes the existing engines sequentially; it
does not yet share all intermediate feature calculations across engines.

Files produced:

- `audit.json`: strict recording audit
- `walk.json`: walk-forward holdout, calibration and regime attribution
- `ablation.json`: full policy and independent comparison policies
- `paper.json`: offline depth-based paper validation
- `manifest.json`: snapshot hash, symbol sequence bounds, explicit settings,
  per-stage status and evidence gates, report byte sizes and SHA-256 hashes

The manifest is written last. If a stage fails, its report is marked blocked
with a stage error; other independent stages continue. An interruption or
snapshot/storage failure may leave an unfinished directory without a manifest.
Use a new output directory for a retry. The manifest includes the simulated
account assumptions, so keep the report bundle local if those are sensitive.

Exit codes: 0 means all *configured evidence gates* passed; 1 means the
pipeline finished but one or more gates did not pass; 2 means an error or
invalid configuration. Reset-only recovery can run research without passing
strict audit. No exit code certifies profitable or deployable trading, feed
completeness, or live execution readiness. A sparse or empty sample is not
successful evidence.

Load a finalized bundle directly into the dashboard:

```sh
python v3/api.py --db RECORDING.sqlite --symbol XAUTUSD --report-dir reports-run-001
```

Bundle mode checks the manifest symbol, expected file names, lengths and
hashes at API startup. Treat bundles as immutable; start the API with a new
bundle path after the next run. The live journal shown in the market tab can
continue to change independently of the offline reports. Individual report
flags remain available and cannot be combined with bundle mode. Dashboard
report loading retains its 64 MiB per-file limit.

## Recording readiness monitor

Before spending time on research replay, check whether a fixed historical
evaluation window is covered by observed trades and displayed books:

```sh
python v3/recording_readiness.py --db RECORDING.sqlite --symbol XAUTUSD --start START_EPOCH --end END_EPOCH --train-seconds TRAIN_SECONDS --test-seconds TEST_SECONDS --out readiness.json --watch-seconds 60
```

Omit `--watch-seconds` for a one-shot check; use Ctrl+C to stop continuous
monitoring. The one-shot exit codes are 0 for a coverage preflight pass,
1 for waiting or blocked coverage, and 2 for a scan/configuration error.
The fixed folds use the same horizon and embargo validation as walk-forward;
set `--horizon` and `--max-book-gap` to the corresponding research settings.

Every check pins a read-only SQLite transaction before the existing strict
audit and a sequence-ordered scan. It reports the requested duration, jointly
observed book/trade duration, the longest observed span, each planned fold,
and whether the whole paper-validation interval is bracketed by one joint
span. Book runs split on excessive effective timestamp/receipt gaps or stale
snapshots (default five seconds); trade runs split on observed trade silence
(default 30 seconds, configurable with `--max-trade-gap`). Trade silence is a
conservative coverage limitation, not proof that the feed dropped trades.
No run bridges a reset, and the strict audit still flags interrupted recordings.
For a reset-only journal, independently covered folds are diagnostic only;
they do not turn a blocked strict audit into a passing one.

The most recent segment reports wall-clock book/trade recency separately from
archived candle freshness, retained contiguous 1m/5m bars, and structure/regime
readiness at the recorded time. Invalid or unordered closed bars block
preflight. Candles alone and persisted candidate/risk events do not extend
joint book/trade coverage. This does not prove that trade order flow, feature
warm-up or executable liquidity were valid throughout every fold.

The full scan is intentionally opt-in, with a minimum 30-second watch interval;
each subsequent scan starts after the previous scan and sleep. Large journals
may take longer, and sustained readers may temporarily retain WAL pages.
The status file is atomically replaced, not the database. The monitor never
automatically launches research, paper execution, or orders.

Load its atomically updated results alongside the research bundle:

```sh
python v3/api.py --db RECORDING.sqlite --symbol XAUTUSD --report-dir reports-run-001 --readiness-report readiness.json
```

Both report options are optional. The Offline Research view reads the
configured status file when opened, on reload and every 30 seconds while
visible. It marks old checks as outdated (after 120 seconds or twice the
configured watch interval, whichever is longer). HTTP polling does not run
full database audits, and cannot choose a different status file path.
A coverage pass is not a trading approval, a successful statistical test,
or verified feed completeness; the actual research runner and paper risk
gates must still be evaluated independently.

## Supervised forward paper sessions

The runtime CLI now automatically enables the forward supervisor whenever
`--paper-config` is supplied. Research-only mode (without this option) is
unchanged. Use a **dedicated paper journal**, not the recording currently
being collected or an old simulated account with different assumptions:

```sh
python v3/runtime.py --symbol XAUTUSD --db FORWARD_PAPER.sqlite --paper-config PAPER_CONFIG.json --target TARGET_POINTS --stop STOP_POINTS --historical-bootstrap
```

Use explicit verified contract assumptions in the paper configuration and
the existing target/stop/cost constraints; the config is validated using the
same rules as offline paper validation, including JSON risk limits. Public
contract discovery and data only are used. No order endpoints or credentials
are involved. A maximum supervised book age/gap of five seconds is enforced
(`--paper-max-book-gap` may tighten it). Runtime and probe CLI writers acquire
a cooperating cross-process SQLite writer lease with an adjacent
`.writer-lock.sqlite` file. The file can remain after exit; the OS/SQLite
releases the lock when the process exits. Do not run an older or custom writer
against the same paper journal because it may not honor the lease.

Every process session records an immutable configuration fingerprint, start,
periodic status heartbeat and normal end in the journal. A flat interruption
cancels pending entry and restarts feature warm-up. If an open simulated
position (including a partially exited position) encounters missing or stale
depth, a feed reset, shutdown, or process restart, the supervisor durably
halts paper fills/entries. A fresh quote after an unobserved gap does **not**
close the exposure at an invented price. The original paper ledger and
partial legs remain intact. A failed paper simulation, a changed account/
strategy configuration on restart, or an unverifiable legacy paper ledger
also halts. Risk-denied setup identities recorded in the ledger are not
retried. The halt is retained across restarts and has no automatic clearance
or manual price override. Inspect the unresolved exposure and preserve the
old journal; a separate new simulated account/journal is required to start
an independent paper experiment. Market research recording can continue
while the paper supervisor is halted.

The dashboard shows session heartbeat freshness, halted/stopped state and
the durable halt reason separately from the open paper position. The
following read-only session report provides UTC daily book observations
(including observed days with no exits), risk denials, entries, fully closed
net points/currency units and all unresolved position information:

```sh
python v3/forward_supervisor.py --db FORWARD_PAPER.sqlite --symbol XAUTUSD
```

For a crashed/unclosed session, book observation counts stop at the latest
durable supervisor event. Counts include observation during halted sessions
and are not proof of complete sessions; old legacy entry/exit/risk outcomes
are included if present and the legacy configuration cannot be assumed.
No open exposure is marked to market or counted as a completed trade.
These are simulated fills and controls, not evidence of executable live
liquidity, profitability or trading readiness.

## Performance qualification (research evidence only)

Qualify an immutable finalized research bundle against explicitly chosen
criteria. The engine does not select a strategy, optimize thresholds, fit on
holdouts or authorize live trading. It requires a criteria JSON file:
there are intentionally no default passing thresholds. Set and freeze your
criteria before viewing the evaluation; the program records the settings but
cannot prove they were chosen in advance. If criteria are changed after
inspecting results, use a new untouched evaluation.

The following is a **format example using illustrative test values**, not
recommended risk levels or expected returns. Replace all values with the
predeclared criteria for your independent research experiment.

```json
{
  "walk": {
    "min_completed": 100, "min_folds": 3, "min_target_rate_lower": 0.4,
    "max_censor_rate": 0.1, "min_expectancy_points": 0.1,
    "min_profit_factor": 1.2, "max_drawdown_points": 20,
    "min_positive_fold_fraction": 0.6
  },
  "calibration": {
    "min_scored": 100, "min_forecast_coverage": 0.8,
    "max_brier": 0.25, "max_ece": 0.1
  },
  "regime": {
    "required_regimes": ["bullish_trend", "bearish_trend", "balanced"],
    "min_completed": 20, "min_expectancy_points": 0,
    "max_unknown_fraction": 0.1
  },
  "paper": {
    "min_closed": 100, "min_observed_days": 20, "min_target_rate": 0.4,
    "min_expectancy_points": 0.1, "min_profit_factor": 1.2,
    "max_drawdown_account_units": 100, "min_positive_day_fraction": 0.5,
    "min_objective_day_fraction": 0.2
  }
}
```

Run the assessor:

```sh
python v3/qualification.py --bundle reports-run-001 --symbol XAUTUSD --criteria QUALIFICATION_CRITERIA.json --out qualification-001.json
```

Add `--forward-db FORWARD_PAPER.sqlite` to assess a separate later paper
journal in a pinned read transaction. The output must be a new file outside
the bundle. Exit code 0 means all configured offline *and forward* criteria
passed, 1 means some failed or remain insufficient (including missing forward
data), and 2 means invalid input or an error. No exit code enables execution.

The assessor verifies the exact report bytes against their bundle manifest
hashes, checks the shared audit/settings and pooled holdout counts, and
retains the runner's native evidence gates. These hashes detect inconsistent
files, not authenticity or feed completeness. Holdout target-rate lower
bound is targets divided by all evaluated attempts, including censored paths
in the denominator; it is a descriptive worst-case bound, not a confidence
interval. The existing IID-only Wilson interval is descriptive and not a
qualification gate. Empty samples, missing required regimes and undefined
profit factors are insufficient, not zero or infinity. Positive-fold
fraction uses all planned folds, including empty folds. Ablation comparisons
remain descriptive and cannot select a replacement policy.

Offline depth-paper results cover the specified full interval (including
development time), not an independent holdout from the walk-forward results.
Paper profit factor uses account-currency outcomes; walk-forward profit factor
uses points. Drawdown uses fully closed positions only, and the daily
denominator includes all observed-book UTC days, including those without exits.
Days are not necessarily complete sessions. The same explicit paper criteria
are applied separately to offline and forward evidence.

Forward qualification requires cleanly ended supervised sessions, no durable
halt or unresolved exposure, no paper events outside confirmed sessions,
no non-reset audit issue, and session start strictly later than the latest
observed event in the frozen offline recording. A new experiment fingerprint
compares contract, simulated account, risk limits, cost, target/stop and
latency/book-gap assumptions. Nominal paper replay cadence must equal the
runtime's five-second cadence. This is not a claim of identical data
acquisition, independent statistical samples, or verified execution quality;
historical sessions started before this feature lack the fingerprint
and cannot pass this gate. Preserve and inspect earlier journals instead of
rewriting them.

Open the saved assessment with the dashboard:

```sh
python v3/api.py --db RECORDING.sqlite --symbol XAUTUSD --report-dir reports-run-001 --qualification-report qualification-001.json
```

The panel shows each measured result and threshold, separately identifies
offline and forward criteria, and rejects a qualification report from a
different bundle when bundle mode is configured. No evaluation is performed
by HTTP requests. The original journal and bundle are not modified.

## Offline execution robustness and stress tests

The stress runner takes one immutable temporary SQLite snapshot, then runs
the existing depth-aware paper simulator on a fixed baseline and 1–16
prespecified adverse scenarios. This is sensitivity research, not an
optimizer or automatic qualification gate. Select the plan before seeing
the results. All scenarios share the same recorded input, fixed evaluation
interval, target/stop, account assumptions and risk limits.

Example illustrative test plan (STRESS_PLAN.json, not expected costs or
recommended risk limits):

```json
{
  "scenarios": [
    {"name": "higher-cost", "extra_cost_points": 0.2, "extra_slippage_points": 0.1},
    {"name": "wider-spread", "spread_ticks_per_side": 2},
    {"name": "thin-depth", "depth_fraction": 0.5},
    {"name": "latency", "entry_latency_add_seconds": 0.5, "exit_latency_add_seconds": 0.5},
    {"name": "joint-friction", "extra_cost_points": 0.2, "spread_ticks_per_side": 1,
     "depth_fraction": 0.5, "entry_latency_add_seconds": 0.5}
  ],
  "bootstrap": {"block_days": 3, "min_days": 20, "min_blocks": 5, "replicates": 1000, "seed": 123}
}
```

Unspecified perturbations are neutral. Each scenario must change at least
one friction adversely. Extra cost and extra slippage are additive
round-trip points charged in the existing cost model; they do not model
a separate price trajectory. The cost change also affects the existing
strategy/risk cost checks and position sizing. Spread widening moves each
displayed bid/ask level outward by the specified integer ticks, and depth
haircuts scale quantities by a positive fraction at most one. These
synthetic execution-only book changes never alter the observed feed data
used by the feature pipeline. Latency changes use the existing simulator
entry/exit waits, not future price interpolation. Existing risk gates
remain active; scenarios outside the simulator's supported cost/latency
range are explicitly infeasible, not forced to produce trades.

```sh
python v3/stress_test.py --db RECORDING.sqlite --symbol XAUTUSD --tick TICK_SIZE --config PAPER_CONFIG.json --plan STRESS_PLAN.json --start START_EPOCH --end END_EPOCH --target TARGET_POINTS --stop STOP_POINTS --out stress-001.json
```

The output must be a new file. The source database is read-only; the
temporary copy requires roughly the journal's disk size and is removed
after the run. Scenarios are sequential, with closed-position metrics,
risk denials, incomplete sampled evidence and unresolved exposure recorded
separately. Differences versus the baseline are descriptive, unpaired
policy outcomes, and are null for an incomplete or insufficient sample.
A zero-trade scenario is insufficient, not a winning strategy. No missing
market interval is invented.

The block bootstrap resamples contiguous observed UTC day blocks with a
fixed random seed until each synthetic series has the original number of
days. Observed zero-exit days remain in the sample. It does not join blocks
across missing dates when constructing eligible blocks or silently discard
isolated observed days. The configured day/block minimums and bounded work
budget must pass; invalid or unresolved scenarios receive no bootstrap.
Reported P05/P50/P95 net totals and daily-close drawdown quantiles are
empirical resamples, not predictive probabilities, intraday drawdown, or
proof of independent complete market sessions. The report cannot establish
robustness on unobserved market regimes.

Exit code 0 means all scenario evaluations and bootstraps were available
(not profitable or qualified); 1 means some evidence is insufficient,
blocked, incomplete or infeasible; 2 means an error. Load the report
independently in the Offline Research dashboard:

```sh
python v3/api.py --db RECORDING.sqlite --symbol XAUTUSD --stress-report stress-001.json
```

No live execution, probability promotion, or scenario selection is enabled.

### Intelligence and decision diagnostics (research only)

Runtime intelligence includes 1m, 5m, 15m and 1h closed-bar structure.
The longer intervals are assembled only from complete, aligned 5m groups.
A gap resets contiguous structure history; partial or stale bars cannot
supply directional evidence. Confluence is the fraction of the four frames
supporting an existing candidate, not a probability or an entry rule.
Missing evidence is explicit, and disagreement with regime, signed flow,
fresh depth or other timeframes is reported without modifying the strategy.

Optional scheduled-event filtering uses a manually supplied, immutable JSON
calendar with UTC epoch seconds. This is a **synthetic format example**, not
real economic news or recommended event buffers:

```json
{
  "symbol": "XAUTUSD",
  "source": "replace with verified calendar provenance",
  "published_at": 1700000000,
  "coverage_start": 1700000000,
  "coverage_end": 1700086400,
  "before_seconds": 300,
  "after_seconds": 300,
  "events": [
    {"id": "example", "title": "Synthetic event", "impact": "high",
     "scheduled_at": 1700040000, "known_at": 1700000000}
  ]
}
```

Supply `--event-calendar calendar.json` to runtime or paper_replay with
their normal arguments. The input is read once, and the SHA-256 version
identity separates filtered forward experiments from ordinary qualification.
High-impact windows block new simulated entries both at signal queueing
and at fill; pending entries are cancelled while the supplied calendar
is unavailable, expires or lacks coverage for the entire guard window.
Open-position management is unchanged. With no calendar the existing
research and paper behavior is unchanged; the report explicitly says
not configured. A calendar's claimed publication, known times and
coverage are user assertions, not independently verified history.
A fresh calendar requires a new runtime session; changing a supervised
paper configuration on an existing ledger retains the existing fail-closed
configuration policy. Use a separate paper ledger for a new experiment.
Filtered replay is separate from baseline bundle qualification; do not
compare or pool it as an equivalent experiment.

Chronological descriptive model drift can be measured against an existing
hash-verified research bundle:

```sh
python v3/model_drift.py --bundle BUNDLE --symbol XAUTUSD \
  --reference-folds 2 --min-completed 50 \
  --max-target-drop 0.10 --max-expectancy-drop 1 \
  --max-censor-increase 0.10 --out drift-001.json
```

These example thresholds are not validated trading settings. Fix the
reference split and thresholds before looking at monitoring results.
Only evaluated, nonoverlapping holdout windows contribute; missing
planned folds, uncovered spans or insufficient completed samples are
explicitly insufficient. Reference and monitoring rates include all
attempts in their denominators for target-rate lower bound and censor
rate; expectancy is weighted by completed outcomes. The report is a
descriptive alert, not a statistical significance test, a live drift
feed, or authorization to retrain/trade. No live execution is enabled.

### Advanced position-management comparison (offline only)

The default runtime and paper replay still use the original fixed stop
and target. To test managed exits, create a separate, prespecified plan:

```json
{
  "policies": [
    {
      "name": "half_at_1R_then_trail",
      "policy": {
        "partial_at_r": 1,
        "partial_fraction": 0.5,
        "break_even_at_r": 1,
        "trail_at_r": 1,
        "trail_distance_r": 1
      }
    },
    {
      "name": "volatility_and_recent_extrema",
      "policy": {
        "trail_at_r": 1,
        "trail_distance_r": 0.75,
        "volatility_window": 20,
        "volatility_multiple": 3,
        "swing_window": 10
      }
    }
  ]
}
```

```sh
python v3/position_comparison.py --db RECORDING.sqlite --symbol XAUTUSD \
  --tick VERIFIED_TICK --config PAPER_CONFIG.json --plan EXIT_PLAN.json \
  --start START_EPOCH --end END_EPOCH --target 12 --stop 5 \
  --min-closed 100 --out exit-comparison-001.json
```

The example levels and thresholds are illustrative, not optimized or
recommended trading parameters. Use the verified contract and your
prespecified research interval and assumptions. One recording snapshot
is pinned for a fixed-exit baseline and each alternate policy, with
identical entry/risk/cost assumptions. The baseline is instrumented for
excursions without enabling any exit adjustments. The source SQLite
recording remains read-only. Each policy runs independently so capital,
cooldowns, and subsequent candidate availability can diverge. Differences
are descriptive unpaired policy outcomes, not predictions. Incomplete,
unresolved or below-minimum-sample policies receive no comparison delta.

R is initial entry-to-stop distance, not account risk or realized return.
The original stop never widens; the original final target remains fixed.
Scale-out quantity is rounded down to the contract quantity step; if
either leg would be below minimum quantity, scale-out is disabled for
that position. A scale-out must wait for a subsequent eligible depth
snapshot and is filled only from displayed liquidity. Partial fills are
durable and never double-consume a quote. A stop, final target, or
timeout takes precedence over an outstanding scale-out. Terminal intent
and management progress are journaled, including after partial fills.
Stops may slip or gap; break-even is the original entry price, not a
guarantee of net zero including fees. Entry risk/reward refers to the
original target; scaled exit payoff can be lower. All entry risk checks
are unchanged; this is not a revised qualified risk/reward policy.

Trailing stops are rounded conservatively to tick, only ratchet toward
profit, and cannot be newly set through the current executable quote.
Optional volatility distance uses the mean absolute changes of recent
observed executable quotes (not candle ATR), and optional extrema use
a contiguous recent quote window (not confirmed candle swing pivots).
Stops apply prospectively. MFE and MAE are observed executable-side
top-of-book excursions from entry through final exit, not complete
market extrema; weighted net points include all exit legs and modeled
costs. Daily realized metrics retain the existing final-close UTC-day
attribution. The engine fails closed on replay feed discontinuities with
unresolved positions. Ordinary runtime cannot recover managed experiment
ledgers; baseline qualification rejects managed exit experiment reports.
Live execution and live probability remain disabled.

### Walk-forward exit optimization (research only)

Prespecify the candidate exit policies, rolling development and holdout
lengths, embargo, minimum closed samples per window, improvement floor,
sensitivity band, and development drawdown ceiling. For example (synthetic
research settings, not validated or recommended thresholds):

```json
{
  "train_seconds": 86400,
  "test_seconds": 43200,
  "embargo_seconds": 3600,
  "min_train_closed": 20,
  "min_test_closed": 10,
  "min_improvement_points": 0.1,
  "near_best_points": 0.25,
  "max_train_drawdown_account_units": 100,
  "policies": [
    {"name": "confirmed_swing", "policy": {
      "confirmed_swing_at_r": 1, "swing_buffer_ticks": 1
    }},
    {"name": "regime_map", "policy": {
      "default": {"break_even_at_r": 1},
      "overrides": {
        "bullish_trend": {"trail_at_r": 1, "trail_distance_r": 1},
        "bearish_trend": {"trail_at_r": 1, "trail_distance_r": 1},
        "balanced": {"partial_at_r": 1, "partial_fraction": 0.5}
      }
    }}
  ]
}
```

```sh
python v3/exit_optimization.py --db RECORDING.sqlite --symbol XAUTUSD \
  --tick VERIFIED_TICK --config PAPER_CONFIG.json --plan OPTIMIZATION_PLAN.json \
  --start START_EPOCH --end END_EPOCH --target 12 --stop 5 \
  --out exit-optimization-001.json

python v3/api.py --db RECORDING.sqlite --symbol XAUTUSD \
  --optimization-report exit-optimization-001.json
```

This pins one read-only snapshot. Each fold resets paper account and
position state, warms the causal pipeline from preceding recorded events,
then runs every fixed candidate on the development interval. The
optimizer chooses a feasible policy by development mean net points,
subject to a minimum improvement over the fixed baseline and a closed
equity drawdown ceiling. Exact ties retain baseline or use lexical
ordering. Missing or incomplete development evidence defaults to the
fixed baseline if that baseline is itself eligible; otherwise no
policy is selected. The development score range and near-best set
describe sensitivity **only across the prespecified candidates**, not a
continuous parameter surface. One chosen policy and fixed baseline are
then evaluated on the chronological, nonoverlapping holdout, with no
holdout-based retuning or ranking of alternate policies. Later folds can
train on earlier, now historical intervals. The common recording audit
uses the pinned recording as a global integrity prerequisite; no
holdout outcome is used in development scoring.

Each window requires sampled book coverage at both edges, bounded gaps,
no interior resets or stale/unordered books, a flat resolved ledger,
no pending unfilled entry, and sufficient closed trades before a
comparison is reported. Completeness of exchange market data remains
unverified. A decline from positive development improvement to
nonpositive holdout improvement raises a descriptive deterioration
warning, not a statistical overfitting test. Fold differences are
unpaired and account resets mean they are not a continuous portfolio
equity curve. Mean holdout delta is null unless every planned holdout
pair is evaluated. A final untouched validation period and independent
forward evidence remain necessary. Up to 24 planned folds and eight
alternate policies are supported; historical replay may take time.

Confirmed swing exits use active, causally confirmed 1m candle pivots
from up to 60 contiguous closed candles (two wings per side). No
future/unclosed or stale bars may contribute. The buffered swing stop
is only eligible after its configured original-R activation, only
tightens the current stop, and does not change the initial stop or
entry sizing. Regime maps choose a policy from the signal-time closed
candle regime and freeze it throughout that position, including recovery;
an unmapped or unknown regime uses the default unless explicitly
mapped. Neither feature is selected by ordinary runtime. The saved
report is displayed in Offline Research; the dashboard checks the
fold plan and stored selection consistency. No live execution,
probability, automatic deployment or performance qualification is enabled.

### Forward operations monitor (read-only)

Run independently while the supervised **paper** runtime writes its
journal, or inspect a stopped ledger. It takes a pinned read transaction,
checks latest reset-separated book/trade observations and recent gaps,
closed candle readiness, supervisor heartbeat, durable halts, unresolved
simulated exposure and session event consistency. No feed continuity is
inferred across a reset. Historical audit findings and current sampled
health are reported separately; a healthy sample is not proof of a
complete exchange feed. The monitor never writes trading journal events,
changes risk rules, clears halts, or places orders.

Example monitor configuration (illustrative thresholds, not validated
trading parameters):

```json
{
  "recent_seconds": 120,
  "max_book_age_seconds": 5,
  "max_trade_age_seconds": 30,
  "min_comparison_closed": 100,
  "max_expectancy_drop_points": 1,
  "max_target_rate_drop": 0.1
}
```

Health alone does not require a research bundle:

```sh
python v3/forward_monitor.py --db FORWARD.sqlite --symbol XAUTUSD \
  --config MONITOR_CONFIG.json --out forward-ops.json \
  --alert-log forward-alert-transitions.jsonl --watch-seconds 30
```

For evidence comparison and the qualification checklist, also supply
`--bundle FINALIZED_BUNDLE --criteria QUALIFICATION_CRITERIA.json`.
An optional `--recording-db RECORDING.sqlite` performs the existing
recording-coverage preflight against that bundle's planned interval
in a separate read transaction. Use distinct forward and offline
recordings, and do not change the predeclared criteria after inspecting
results. The monitor verifies the bundle's hashes on each check and
runs the existing qualification logic against the same pinned forward
report used for the health summary. The full forward qualification
still needs cleanly ended sessions; monitoring an active session is not
qualification.

Comparisons use only the contiguous prefix of durably cleanly ended
sessions before an unfinished or failed session. Never silently skip
a failed session. A separate prefix report is recomputed within the same
read transaction, excluding later observations, risk events and exits.
The fixed forward experiment must match the baseline offline account,
cost, simulator and nominal cadence assumptions and begin strictly
after the frozen offline recording. Calendar-filtered and managed
exit experiments need separate qualification. Both sides must have
sufficient closed samples; missing, unresolved or incompatible evidence
produces no degradation delta. Differences in mean net points and
final-target rate are descriptive, unpaired closed-position comparisons,
not predictions or a test of statistical significance. Drawdown and
profit factor remain in the separate metrics; differences in period
length and exposure are not normalized. Active-session metrics are
explicitly provisional.

The watch command atomically replaces only the configured monitor
report, and optionally appends alert-code/severity transitions (including
clears) to a local JSONL log. Restarting the monitor can repeat the
initial alert set. It does not send external notifications or run a
background service after the command stops. Exit code 0 means no
current alerts in a single check; 1 means alerts; 2 means a monitor
or configuration error. A no-alert idle ledger is not a healthy live
stream or qualified strategy. The full audit and optional recording
preflight scan can be expensive on large journals; check elapsed time
and increase the watch interval as needed.

```sh
python v3/api.py --db FORWARD.sqlite --symbol XAUTUSD \
  --operations-report forward-ops.json
```

The Offline Research dashboard reads just the configured saved report,
shows snapshot age, critical/warning alerts, closed-session performance
differences and a conservative checklist. It does not repeatedly scan
the journal from HTTP polling. Freshness at the saved check is not
current freshness; aged samples and stale reports are labeled.
Independent data completeness, live execution authorization, and
real-money readiness remain explicitly unverified or disabled.

### Unified local automation (research and paper only)

Copy `automation.example.json` and `monitor.example.json` to your
local configuration directory (or keep them alongside the scripts).
Edit the recording path and **verify the XAUTUSD contract tick size**;
the example tick is illustrative, and the runtime verifies the
configured assertion against public contract discovery. All config
paths are relative to the launcher config file. The database parent
directory must exist. Use a dedicated empty work directory, distinct
from input journals, configs and reference bundles.

```sh
python v3/automation.py --config v3/automation.example.json --plan
python v3/automation.py --config v3/automation.example.json
```

The first command is a dry plan: no network, subprocesses or database
writes. The second runs in the foreground. The sample enables the
research recorder with historical bootstrap, local loopback dashboard, periodic health report,
verified backups and UTC daily summaries. It explicitly disables paper
entries, scheduled research and external notifications. Stop any
existing cooperating recorder using the same journal before switching
to this launcher; its writer lease prevents concurrent writers. Press
Ctrl+C to stop. On POSIX the launcher requests cooperative shutdown
via SIGINT; on Windows it uses a new console process group and
Ctrl-Break (with a SIGINT bridge in runtime). If a child does not stop
within the grace period it is terminated/killed and marked forced
stop. A paper ledger may retain unresolved simulated exposure;
the existing recovery supervisor must reconcile it. **No automatic
restart of the paper process is attempted.** Inspect the durable
ledger and `launcher.json` before explicitly restarting. Other
services have bounded retries and backoff. This is a foreground local
supervisor, not an installed OS background service or watchdog that
survives its own process failure.

To opt into paper collection, replace `"paper": null` with a separate
ledger and explicit validated static-cost account configuration:

```json
{
  "db": "forward-paper.sqlite",
  "tick": 0.1,
  "target": 10,
  "stop": 4,
  "historical_bootstrap": false,
  "config": "paper-account.json",
  "entry_latency": 0.25,
  "max_book_gap": 5
}
```

Again these are example simulator settings, not verified trading
parameters. A verified event calendar is optional using
`"event_calendar": "calendar.json"`. Dynamic fee estimates are not
accepted by this launcher version; use the existing standalone runtime
if that separate experiment is needed. The optional monitor
`"bundle"` and `"criteria"` fields pin an explicitly selected finalized
offline bundle and qualification thresholds. The dashboard binds only
to localhost, and the launcher does not automatically promote a new
research bundle to that reference.

To schedule read-only research, replace `"research": null` with a
prespecified rolling interval and explicit simulation account config:

```json
{
  "interval_seconds": 86400,
  "lookback_seconds": 604800,
  "lag_seconds": 120,
  "train_seconds": 172800,
  "test_seconds": 86400,
  "horizon": 3600,
  "max_gap": 5,
  "cost_points": 0.1,
  "target": 10,
  "stop": 4,
  "config": "paper-account.json",
  "min_samples": 100,
  "min_closed": 100,
  "calibration_min_folds": 3
}
```

These are illustrative and require adequate observed data. The
window ends at the minute boundary before the configured lag.
Recording readiness is checked first. A blocked/incomplete interval
produces a readiness report instead of fabricated backtest results.
Each research run creates a new interval-named directory; existing
directories are not overwritten. The research task records the native
evidence result and never selects a strategy for execution. Scheduled
jobs and service restarts reject changed launcher/config input hashes;
explicitly restart the launcher to adopt changes. Do not edit actively
used account, monitor or bundle files in place.

The dedicated work directory contains rolling 5 MiB child logs
(three archives per service/job), latest launcher and operations
status, readiness report, alert transitions, verified SQLite backups,
research bundles and one immutable daily summary per prior UTC day.
Jobs are serialized so backup/research/daily work does not overlap.
Backups are consistent SQLite snapshots of committed data, including
WAL rows; quick_check, event counts and SHA-256 are verified before
publication. Retention is applied **only** to matching verified backup
directories for that source and symbol after a new backup succeeds.
No original recording, research bundle or unrecognized backup is
deleted. Corrupt or changed backups are retained for manual review.
Restores are deliberately manual, with the writer stopped and
verification before using a new ledger path. Daily forward figures are
provisional; a missing observed day is null, not zero; recording audit
is cumulative as of check time. Failed jobs retry on the next scheduled
interval, rather than spinning.

Telegram is opt-in: set `"telegram": true` and provide
`JEWELS_TELEGRAM_BOT_TOKEN` and `JEWELS_TELEGRAM_CHAT_ID` in the local
process environment. Do not put these in the JSON or commit them.
The bot sends only monitor alert codes and severities on changed
alert sets (including a clear), not prices, balances, trade details
or strategy output. Delivery outcomes are recorded without credentials.
A failed/ambiguous send is not retried automatically. This integration
requires outbound Telegram access and has mocked tests; real delivery
requires your own bot and chat authorization.

No live execution, account order submission, qualification promotion
or automatic trading is enabled by any automation command.

### Release validation — deterministic synthetic workflow

Run from the repository root, using new output directories:

```sh
python v3/release_validation.py --out release-check --fixture-seconds 3900
```

The fixture drives the actual runtime trade/book handlers over 65 minutes
of **accelerated synthetic timestamps** (not 65 minutes of wall-clock
or exchange observation). The configurable fixture length is an even
180–7200 seconds. It verifies strict journal audit, closed-candle
warm-up, coverage preflight, hash-pinned research bundle, paper-depth
probe, disconnection and interrupted-exposure recovery, operations
monitor and qualification, a verified SQLite backup, and the loopback
dashboard HTTP routes. The paper entry used by the recovery checks is
an explicitly injected synthetic probe, not an alpha signal. The fixture
must not qualify for live trading; all synthetic reports and journals
are isolated in the new output directory. Never use them as market data
or merge them into a real forward ledger.

The report records stage-specific elapsed and process CPU seconds,
recording file size, retained trade and candle counts, process peak
RSS where supported, and decoded-row counts for full versus filtered
journal recovery. These are local synthetic measurements, not
production capacity or exchange completeness guarantees. Journal
recovery now filters candidate, position and supervisor event kinds
before JSON decoding; an additive symbol/kind/sequence SQLite index
supports the filter. The first writer open of an existing journal
creates the index if absent; allow disk space and time for this
migration, and use the ordinary writer lease. The unfiltered market
replay and per-event durable commits are unchanged.

Optional local browser smoke (install Playwright and Chromium in your
local environment first):

```sh
python -m pip install playwright
python -m playwright install chromium
python v3/release_validation.py --out browser-check --fixture-seconds 180 --browser
```

The browser smoke exercises market and research tabs, reload, saved
qualification and operations reports, JavaScript errors and whole-page
horizontal overflow at 1440x900 and 390x844, for both recording and
forward fixtures. Screenshots are retained in the output directory.
Requested browser checks fail rather than being silently skipped if no
working Chromium is installed. The CI workflow runs unit/integration
and short synthetic smoke jobs on Linux and Windows, plus an Ubuntu
browser job with screenshots as artifacts. A configured CI job is not
evidence that its platform has passed; inspect the actual workflow run.

Remaining external release gates: real public-feed stability over
extended wall-clock intervals, an actual independently verified
recording and out-of-sample backtest, sufficient clean forward paper
sessions with matching frozen assumptions, laptop resource profile,
Windows foreground shutdown verification, and optional actual Telegram
delivery. The synthetic report intentionally leaves real-market
performance, feed completeness and live execution unauthorized.

## Real-recording validation campaign (offline)

Use `validation_campaign.py` to coordinate evidence collection in a single
new output directory. This is not a trading signal, deployment promotion,
or a substitute for an independent recording/provenance check.

1. Copy `v3/validation_campaign.template.json` to `CAMPAIGN.json`.
   Replace **every** null and placeholder with your verified contract,
   recording timestamps (Unix seconds), paper assumptions and prespecified
   evidence requirements. The template deliberately makes no recommendation
   about strategy parameters, trading size or acceptance thresholds.
   See the qualification, stress and exit-walk-forward sections for schemas.
   Choose the reserved policy and all thresholds before evaluating outcomes.
2. Reserve a chronologically later interval beyond the development end by
   at least the walk-forward horizon plus twice the quote gap. The development
   interval requires at least two complete walk-forward folds. Record enough
   data for the requested periods (and warm-up); the continuous coverage
   preflight must pass, including the reserved interval and embargo.
3. Run from the repository root, with a new output path:

```sh
python v3/validation_campaign.py --db RECORDING.sqlite --plan CAMPAIGN.json --out campaign-001
```

The campaign pins a read-only SQLite snapshot including committed WAL rows,
records its SHA-256, audits continuous book/trade coverage, and creates a
separate development database with all observations from the reserved start
onwards removed. It runs the existing immutable research bundle, baseline
qualification, execution stress/bootstrap, and chronological exit-policy
optimization against that development database. It leaves the reserved
performance comparison unrun if development evidence is inadequate; otherwise
it evaluates exactly the fixed baseline and one explicitly predeclared
management policy on the reserved interval, without choosing a winner.

`campaign.json` is the final summary and includes hashes of published
reports. Status `evaluated` means the development criteria and evaluation
sample gates passed, not that the reserved policy was profitable or that
forward paper qualification passed. Other statuses are `blocked`,
`insufficient_or_criteria_not_met`, and `error`; these return a nonzero
exit code. Qualification still requires separate, later supervised forward
paper evidence. Preserve the exact plan and source; repeating a campaign
after inspecting its reserved outcomes is no longer independent holdout
validation. The source label is supplied by the operator, not proof of
real-market provenance. No campaign can enable orders or live probability.

## Extended operational reliability (recording and supervised paper)

A bounded, read-only continuity report is available independently of trading
performance. Choose a completed UTC/Unix observation window (up to 31 days):

```sh
python v3/operational_reliability.py --db RECORDING.sqlite --symbol XAUTUSD --role recording --start START_EPOCH --end END_EPOCH --out recording-reliability.json
python v3/operational_reliability.py --db PAPER.sqlite --symbol XAUTUSD --role paper --start START_EPOCH --end END_EPOCH --out paper-reliability.json
```

The reports pin a read transaction and record its last symbol sequence.
They credit only intervals bracketed by valid timestamped observations inside
the half-open requested window: book and trade jointly for recording, and
additionally consecutive fresh observing supervisor heartbeats in the same
session for paper. Reset markers, invalid timestamps, excessive gaps,
session transitions, non-observing heartbeats and durable halts cut continuity.
No boundary extrapolation or outage interpolation is performed. The gap
settings are operational observation limits (book at most 5s, trade at most
30s, heartbeat at most 20s); paper book gaps also respect the durable session
setting. Uncovered seconds are **unverified time**, not measured process
downtime: a quiet market, deliberate stop, missing observations, or boundary
truncation may account for them.

The report includes stream and joint covered time, longest continuous span,
gap and reset counts, session restart/unclean-end evidence, and scan wall/CPU
time, rows scanned and logical database bytes. Profiling measures the
reporting scan, not sustained runtime CPU/RAM or venue capacity. Timestamp
coverage does not validate every payload or prove exchange completeness.
Run the existing full audit and qualification separately; no orders are
enabled and no market-performance conclusion follows from coverage.

Scheduled UTC daily summaries now include `recording_reliability` and, when
a separate paper ledger is available, `forward_reliability` for the exact
previous UTC day. Each role's cumulative audit/performance and daily
telemetry use the same pinned read transaction; the two journals are not
asserted to be synchronized. A missing paper journal remains unavailable,
not a zero-profit session. Existing daily files remain immutable.

Restart regression tests also create a child process that commits a simulated
paper entry and exits abruptly without cleanup. Reopening the ledger must
latch a durable halt on recovered exposure, preserve the position and refuse
to fabricate a terminal fill. This is a local synthetic crash test, not
live-exchange evidence or a Windows process-shutdown certification.

## Production dashboard and startup preflight

The automation launcher now opens the **System & daily reports** tab with
its configured work directory and expected configuration identity. For
standalone read-only viewing, pass the directory explicitly:

```sh
python v3/api.py --db RECORDING.sqlite --symbol XAUTUSD --production-dir AUTOMATION_WORK
```

The loopback-only `/production` route reads only its configured directory;
query parameters cannot choose a file. It projects launcher state, service
launch/restart counts, and the previous 14 completed UTC days, with missing,
invalid and outdated evidence distinguished. Historical coverage is
observed continuity, not process uptime. Paper totals cover only available
saved daily rows and are provisional; days without reports are not filled
with zeros. The checklist never substitutes process state for independent
feed, strategy or execution qualification.

Before starting automation, use:

```sh
python v3/automation.py --config YOUR_AUTOMATION_CONFIG.json --check
```

The check validates the configured input files, existing journal schema,
dependency presence, work-directory ownership markers, free volume space
and Telegram credential format when enabled. It does not start children,
create databases, acquire a writer lease, bind a port, connect to a feed,
or send notifications. A missing not-yet-created journal is a waiting
condition; malformed inputs or blocked checks return nonzero. It does not
certify platform, venue or runtime capacity. Use the ordinary explicit
foreground launcher after reviewing the result.

## Laptop deployment commands

Use the existing, reviewed automation configuration, with real journal paths
and contract settings. The deployment entry point coordinates installation,
foreground operation, status, maintenance, synthetic acceptance, and the
prespecified recording campaign. Nothing here enables exchange orders.

From the repository root, create a dedicated environment and install the
declared requirements (requires a package index connection on your machine):

```sh
python v3/deployment.py install
```

Installation refuses unrelated existing environment directories. It can retry
dependency installation in an environment it created and marked. If virtual
environment creation itself fails, choose a new dedicated directory using
`--venv`; no existing environment is deleted. The install command checks
installed dependency consistency, not actual market connectivity.

On Windows PowerShell use the environment interpreter:

```powershell
.\.jewels-venv\Scripts\python.exe v3/deployment.py check --config YOUR_AUTOMATION_CONFIG.json
.\.jewels-venv\Scripts\python.exe v3/deployment.py start --config YOUR_AUTOMATION_CONFIG.json
```

On Linux/macOS replace the interpreter with `./.jewels-venv/bin/python`.
Start stays in the foreground; in a second terminal with the same reviewed
configuration request a cooperative shutdown:

```sh
python v3/deployment.py status --config YOUR_AUTOMATION_CONFIG.json
python v3/deployment.py stop --config YOUR_AUTOMATION_CONFIG.json
```

Stop is bound to the current launcher's random incarnation and configuration
identity, not a persisted PID. A stale or changed launcher is never signaled.
The stop request is polled by the supervisor, which uses the existing child
shutdown logic. The default wait is 90 seconds; `--wait-seconds 0` only
requests shutdown. If confirmation times out, inspect the foreground console;
do not start a second writer. Ctrl+C remains the manual fallback. A
confirmed stopped launcher does not assert that paper exposure was resolved;
the durable paper ledger and halt state remain authoritative. Forced child
termination is reported separately and returns nonzero. The startup check
also recognizes SQLite's own temporary launcher lease rollback journal.

Read-only storage checks, with optional expensive SQLite integrity and
backup verification:

```sh
python v3/deployment.py maintenance --config YOUR_AUTOMATION_CONFIG.json --quick-check --verify-backups
```

Reports include volume free bytes, approximate DB/WAL/SHM bytes, logical
page allocation, free pages and latest named backup verification. The
maintenance command neither checkpoints, vacuums, deletes, prunes nor
restores a database. The most recent named backup is checked without
silently falling back to an older copy; missing backups remain explicit.

Run synthetic deployment acceptance and prespecified real-recording
validation separately (choose new output directories):

```sh
python v3/deployment.py accept --out deployment-acceptance
python v3/deployment.py validate --config YOUR_AUTOMATION_CONFIG.json --plan CAMPAIGN.json --out validation-001
```

The acceptance fixture is offline and synthetic. Use `--browser` only
with working Playwright/Chromium. Validation requires a genuine recording
and a completed, prespecified campaign plan with matching symbol/tick;
it does not promote live execution. Actual Windows console termination,
long-duration real feed reliability and independent market performance
remain external acceptance requirements.

### Recorded signal analytics (no paper service required)

The **Signal analytics** dashboard tab reads the recording journal directly;
it uses an IST calendar date (including signals whose forward outcome extends
into the next day), independent of the UTC production reports. Select the date
and an additional round-trip cost in points, then click Analyse day.

CLI equivalent, from the repository root:

```sh
python v3/signal_analytics.py --db PATH_TO_RECORDING.sqlite --symbol XAUTUSD --date 2026-12-24 --cost-points 0
```

The read-only endpoint is `/signal-analytics?date=2026-12-24&cost_points=0`.
The date defaults to today IST. The work is bounded to one day and at most
500 candidate records (larger days return an explicit request error).
Each candidate is evaluated independently using the existing quote replay
semantics: first quote strictly after journal receipt, reference distances
rebased to the simulated entry, opposite-side exit, up to one hour after
entry. A reset, gap longer than five seconds, invalid quote or reversed
quote clock censors an unfinished outcome; missing forward observations are
pending only while fresh and inside the horizon. Censored/pending excursions
are partial. Completed-only averages exclude them. Costs default to zero
additional points, not zero spread; fees and slippage are not estimated.
Results are descriptive, potentially overlapping candidate observations, not
actual fills, portfolio returns, calibrated probabilities or qualification.
Historical regime attribution uses the matching same-receipt intelligence
snapshot; unmatched context remains unknown. Rejection counts describe
decision snapshots (not independent rejected trade opportunities).
Existing journals are not migrated or modified. No execution is enabled.

### Automatic multi-day signal reports

With the existing `"daily_report": true` automation flag, a separate hourly
`signal-daily` job creates immutable reports for missing days within the last
14 completed IST calendar dates. A day is eligible at 01:00:10 IST the next
day, allowing the longest replay window to finish. The existing UTC
operational summary is unchanged. Each saved report uses its own pinned read
transaction, the configured recording journal and recording cost assumption;
it is a historical observation, not proof of feed completeness. Existing
files are never overwritten by the job, even if corrupt or from a different
source/settings. Failed days are reported and retried on subsequent runs.

Run the job manually from the repository root if desired:

```sh
python v3/automation_jobs.py --config v3/automation.local.json signal-daily
```

Reports are saved under the configured work directory in
`signal-daily/YYYY-MM-DD.json`. The Signal Analytics tab shows 7- or 14-day
trends via `/signal-trends?days=7` (range 1–14). Missing files, invalid reports,
days with no decision evidence, days awaiting the outcome horizon and cost
mismatches are distinct. A source path mismatch is treated as unavailable;
changing the cost assumption does not silently pool incompatible reports.
A day with actual decision snapshots and no candidates is a valid observed
day. Completed-candidate weighted means and outcome counts are descriptive;
overlap, varying strategies/configurations and incomplete feeds preclude
portfolio or independent-sample inference. Historical cost is modeled with
the configured assumption at report generation; it is not a verified fee.
Per-day details remain available through direct read-only replay. The
automation API explicitly uses the recording DB for both signal views even
when the market/paper ledger uses a separate paper DB. The saved reports do
not authorize execution, qualify strategy performance, or calculate live
probabilities.

### Rejection and missed-opportunity diagnostics

New offline ablation reports include `evaluation.rejection_diagnostics` and
are shown in the **Offline research → Filter rejection and missed-opportunity
research** panel. Existing saved reports remain valid; their new panel is
unconfigured until a fresh ablation report is produced.

At each causal replay snapshot, record the full policy's first rejection
reason and which individual existing ablations would produce a candidate.
Count repeated recovered snapshots separately from unique first alternative
opportunities. A new counterfactual candidate must first appear for that
policy at a snapshot without a full-policy candidate, and the full strategy
must not have already accepted its model/side/trigger in that reset-delimited
segment. Later full acceptance does not retroactively delete the earlier
opportunity. This is an earlier alternative opportunity, not necessarily a
permanently missed trade. Baseline-only candidates are excluded.

Only evaluated holdout windows contribute to metrics. Each omission uses
the same quote replay, reset boundaries, horizon/embargo, boundary purge,
non-overlap rule and additional cost as the existing comparisons. Rejection
reasons are first-failure labels (not exhaustive filter attribution).
Counterfactual variants are never pooled, fitted, ranked as trading
recommendations or exposed to the live selector. Incomplete evidence,
stale quotes, malformed input and other shared safety gates remain intact.
Targets, stops, timeouts and censored outcomes are descriptive; no probability
or execution qualification is inferred.

Bundle ablations retain the existing default selection parameters
(target 10, stop 5, selection cost 0, max spread 1) for compatibility.
To study a different deployed selection configuration **offline** using only
the recording journal, run a standalone ablation with explicit parameters:

```sh
python v3/ablation.py --db RECORDING.sqlite --symbol XAUTUSD --tick TICK_SIZE --start START_EPOCH --end END_EPOCH --train-seconds 14400 --test-seconds 7200 --cost-points OUTCOME_COST --selection-target 10 --selection-stop 4 --selection-cost-points SELECTION_COST > ablation-new.json
```

Use verified recording tick, configured target/stop and selection cost, and
a prespecified UTC epoch analysis window containing complete development and
holdout folds. Outcome cost is separate from the selection cost gate;
`--selection-max-spread` defaults to 1. The example target/stop values match
a 10/4 configuration, not an instruction to change the runtime. Configure a
new offline bundle or the standalone dashboard's `--ablation-report` flag
to display saved diagnostics; the live recording service does not run
ablation analysis. Computation may be expensive on long journals, so run on
a recording backup or during a scheduled offline research pass. Existing
execution and qualification gates are unchanged.

### Prespecified strategy parameter sensitivity (offline)

The standalone `parameter_sensitivity.py` study compares up to 12 explicitly
declared parameter variants to a baseline. It calculates shared causal market
features once per sampling snapshot, deduplicates triggers independently per
variant and reset segment, and retains the existing freshness, readiness,
structure/auction, stacked-imbalance and net reward/risk gates. The only
research knobs are target and stop distances, directional delta/depth minimums,
number of stacked-imbalance groups (at least one), and aligned-break age
(at most 300 seconds). The public runtime selector and automation config
do not expose these knobs.

Copy and review `parameter_sensitivity.example.json`. It is an illustrative
10/4 baseline with one-factor variants and explicit cost, sample, censor,
span, development and holdout criteria, **not** an optimized recommendation.
Use a prespecified UTC epoch analysis window of at most 31 days (1–24 complete
holdouts), with enough data and a selection cost matching the recording
configuration. The baseline must match the native recording settings when
using the automation config. The outcome cost is a distinct modeled expense.

From the repository root (substitute real UTC epoch seconds):

```sh
python v3/parameter_sensitivity.py --config v3/automation.local.json --plan v3/parameter_sensitivity.example.json --start START_EPOCH --end END_EPOCH
```

Run on a backup when possible, using `--db RECORDING_BACKUP.sqlite --symbol
XAUTUSD --tick VERIFIED_TICK --out NEW_REPORT.json` instead of `--config`.
Replay audits the entire input journal and may be expensive for long
recordings. Only observed reset boundaries are used; other global audit
issues block research. No replay runs in the dashboard server.

The default config-mode output is the existing automation work directory's
`parameter-sensitivity.json`; it is never overwritten. For another study,
choose a new `--out` file. The supervised dashboard automatically reads the
default report; a standalone API can read a different file via
`--sensitivity-report NEW_REPORT.json`. View **Offline research →
Entry-parameter sensitivity** after refreshing the updated dashboard.

The comparison ranks only development mean net points among variants meeting
the specified minimum completion count and maximum censor rate. A positive
variant score and minimum improvement are required to move from baseline;
incomplete development comparisons fall back to an eligible baseline, and
an unavailable baseline means no selection. Only baseline and the frozen
selection are evaluated in each holdout. Quote outcome paths exclude
boundary-crossing and overlapping opportunities and cannot cross resets.
Missing/partial folds are explicit; observed span does not establish complete
market coverage. Holdout differences are unpaired descriptive estimates,
not portfolio returns or proof of a trading edge. The study does not change
live settings, schedule trading, or grant execution qualification.

### Regime-specific parameter optimization (offline)

Prespecify one grouping dimension (`direction`, `volatility`, or
`combined`) and reuse a reviewed parameter-sensitivity plan. Each fold
evaluates candidate groups in development only; a variant must satisfy all
the same sample, censor, improvement and baseline-comparison requirements.
Unknown groups, groups with no candidates, and incomplete comparisons use
the unchanged baseline. The baseline fallback is not evidence of an edge.

```sh
python v3/regime_optimization.py --config v3/automation.local.json --plan v3/parameter_sensitivity.example.json --dimension direction --start START_EPOCH --end END_EPOCH
```

Choose UTC epoch bounds before looking at outcomes. The config-mode report is
`regime-optimization.json` in the automation work directory; choose a new
`--out` for each subsequent study. The standalone dashboard can use
`--regime-optimization-report NEW_REPORT.json`. View **Offline research →
Regime-specific parameter optimization**. Run offline on a recording backup
when possible, as for parameter sensitivity.

The frozen mapping routes candidates by contemporaneous closed-bar context.
All routed candidates are merged chronologically for a single holdout
assessment, with reset boundaries, duplicate-trigger exclusion per segment,
boundary purging and one global overlap embargo across groups and models.
Development groups are assessed separately, so their scores do not represent
combined portfolio returns. Only first observed candidates per variant and
trigger are replayed; a later appearance of a trigger first seen while that
variant was not routed is not reconstructed. Missing context uses baseline.
Holdout results compare the same window but not necessarily the same trades,
and no live or paper trading parameters are modified.

### Transaction cost and execution feasibility (offline)

This independent study analyzes persisted recording-journal candidates, even
when paper mode is disabled. It tests up to eight explicitly selected sizes
in displayed book quantity units. Copy `execution_feasibility.example.json`
to a local plan and supply verified decimal maker/taker fee rates (e.g. a
hypothetical 0.05% is 0.0005), a stress taker fee at least as high as taker,
and reviewed sizes. Confirm the product is linear and quote-settled and
the order-book quantities are expressed in the same contract units. Only then
set both verification flags to true. The example intentionally fails
validation until these assumptions are supplied; it is not an exchange quote.

```sh
python v3/execution_feasibility.py --config v3/automation.local.json --plan v3/execution_feasibility.local.json --start START_EPOCH --end END_EPOCH
```

Choose an offline UTC epoch window up to 31 days (at most 1000 candidates;
narrow the window if exceeded). Alternatively use `--db BACKUP.sqlite
--symbol XAUTUSD --out NEW_REPORT.json`. The CLI pins a read-only SQLite
transaction, checks database integrity, and never overwrites a report.
The default report is `execution-feasibility.json` in the automation work
directory. View Offline research → Transaction cost and execution feasibility,
or use the standalone dashboard `--execution-feasibility-report` option.

For every signal, the first valid post-receipt and latency book fixes the
best-quote benchmark. Targets/stops are distance-rebased to that quote;
the first subsequent book crossing a threshold or reaching the horizon is
the common exit snapshot across sizes. Both sides walk displayed depth.
Incomplete entry or exit depth is explicitly unfilled; resets, gaps, stale
or unordered books and missing depth censor the path. No P&L is assigned
to an unresolved simulation. The window end is exclusive. Context labels
come only from a matching adjacent same-receipt intelligence record.

For completed simulations: mid-to-mid gross minus spread and depth slippage
equals snapshot fill gross; subtract price-proportional taker fees on both
legs to obtain net points. Costs are per price unit for a verified linear
quote-settled contract; no funding, taxes, rebates or other charges modeled.
The maker-fee-only calculation changes rates on the *same taker fills*;
it is not an estimate of passive order fills. The stress rate is a fee-only
sensitivity, not an order-book stress test. Mean outcome metrics condition
on complete simulations; the paired difference against the smallest size
uses only common completed signals. Independent candidates may overlap and
reuse displayed liquidity; results are not a portfolio equity curve.
Snapshots cannot verify actual execution, queue priority, latency beyond
the entry assumption, exit latency, fill availability, or market completeness.
Do not infer live readiness from results. No runtime or execution
configuration is changed.

### Adaptive signal-quality evidence scoring (research only)

New intelligence snapshots include `signal_quality`, a versioned 0–100
evidence score with a compact, reproducible input record. It is **not a
probability**, not a risk score, and never affects candidate creation,
paper entry or live execution. It adapts to candidate direction and model
context using fixed, prespecified weights:

| Evidence | Maximum points |
|---|---:|
| Model-specific regime fit | 15 |
| Closed, fresh 1m/5m/15m/1h directional alignment | 20 |
| Directional normalized order-flow delta | 20 |
| Aligned minus opposing stack groups (saturates at three) | 10 |
| Directional displayed depth imbalance | 15 |
| Spread relative to reference stop distance | 10 |
| Break-trigger recency (decays over 300 seconds) | 10 |

The full readiness checks plus closed, fresh 1m/5m structures are required.
Missing 15m/1h evidence earns no points rather than rescaling the score.
Spread-to-stop is a friction proxy, not a fill/fee model. No weights are
learned, and no threshold is authorized. Current fresh intelligence shows
the breakdown in the Market view; recorded signals display scores only
when a matching same-receipt intelligence record can be verified.
Legacy records lacking these inputs remain explicitly unscored.

To validate historical score buckets, choose chronological development and
holdout bounds *before* inspecting outcomes. Use explicit extra cost points
beyond spread; supply the actual reviewed assumption rather than copying an
unverified rate:

```sh
python v3/quality_validation.py --config v3/automation.local.json --start START_EPOCH --cutoff CUTOFF_EPOCH --end END_EPOCH --cost-points REVIEWED_COST
```

Max window: 31 days, 2000 candidate records. The horizon defaults to 3600 s,
maximum quote gap to 5 s, minimum completed per bucket to 30 and maximum
censor rate to 10%. The pinned read-only study freezes a sequence prefix,
deduplicates recorded model/side/trigger keys, excludes boundary-crossing
labels and globally embargoes overlapping opportunities (including unscored
ones), and censors quote paths at feed resets, invalid or stale observations.
Quotes do not verify fills. No score fit, threshold selection or probability
calibration is performed. Compare development and untouched holdout buckets
separately in Offline research → Signal quality · historical bucket
validation; small or censored samples are not qualified evidence.
The default output is `quality-validation.json` in the automation work
directory; use a fresh `--out` on later runs, or use `--db BACKUP.sqlite
--symbol XAUTUSD --out NEW_REPORT.json`. The standalone dashboard accepts
`--quality-validation-report`. The VM needs the updated recorder to collect
new score inputs; existing data is not rewritten.

### Adaptive score threshold and shadow strategy validation (offline)

`shadow_filter.py` compares the unfiltered recorded-candidate baseline with
a prespecified minimum evidence-score grid. Copy and review
`shadow_filter.example.json` before analyzing outcomes. Example thresholds
40/60/80 are research hypotheses, not recommended entries. A threshold
rejects missing/unverified scores and values below the threshold. The
baseline includes original unscored candidates, just as before.

Development selection requires baseline and variant sample/censor minima,
minimum verified score coverage among valid non-boundary development
candidates, minimum attempted-signal retention versus baseline, a positive
variant mean, strict mean improvement and the declared minimum total
net-point improvement. Rank eligible variants by mean, then total, then
less restrictive threshold. No qualifying threshold means baseline fallback.
The frozen holdout evaluates only baseline and the selected policy;
insufficient coverage/retention or deteriorating results are reported, not
used to change the selection. The same example's holdout minimum is
separate from the development minimum.

```sh
python v3/shadow_filter.py --config v3/automation.local.json --plan v3/shadow_filter.example.json --start START_EPOCH --cutoff CUTOFF_EPOCH --end END_EPOCH --cost-points REVIEWED_COST
```

Prespecify chronological UTC epoch bounds and the extra cost beyond spread.
The window is at most 31 days and 2000 recorded candidates. The default
3600s horizon and 5s quote continuity limit follow quality validation. The
journal is opened read-only and a pinned transaction supplies all evidence.
Use a recording backup if possible. Each policy independently filters
before its chronological overlap embargo: rejecting a candidate may allow
a later candidate that the baseline skipped. Duplicate recorded triggers,
invalid candidates and boundary-crossing labels are excluded. The study
does not reuse baseline-only labels to evaluate the filtered policy.
Labels are cached only for attempted development policies and the two
frozen holdout policies, with reset/gap/staleness censoring.

The holdout difference table distinguishes profitable/losing completed
baseline attempts rejected by the filter, baseline attempts displaced by
overlap, and newly admitted attempts. Outcomes of rejected candidates that
the baseline also skipped are intentionally not imputed. Means and totals
use only completed quote simulations; censored paths are counted and
never assigned P&L. Unpaired totals are not portfolio returns and cannot
verify fills or prove profitable live trading. No runtime, paper or live
entry rule is modified; old recordings without quality inputs can cause
baseline fallback.

The default report is `shadow-filter.json` in the automation work directory.
Use a new `--out` for another study, or `--db BACKUP.sqlite --symbol XAUTUSD
--out NEW_REPORT.json` instead of config mode. The API supports
`--shadow-filter-report`. View Offline research → Signal threshold · shadow
comparison. No existing report is overwritten.

### Continuous prospective forward shadow monitoring (optional, research only)

The supervisor can run an independent, read-only recording observer
(`forward_shadow.py`). It does not turn on paper mode, contact the exchange
or modify candidates. The configuration defaults to `"shadow": null`;
enable only after reviewing a fixed score threshold and cost assumptions.
For example, the following is an illustrative local config block, not a
validated choice of threshold or costs:

```json
"shadow": {
  "campaign": "research-01",
  "threshold": 80,
  "interval_seconds": 30,
  "horizon": 3600,
  "max_gap": 5,
  "cost_points": 0
}
```

Replace the example threshold and cost with reviewed research assumptions.
The campaign starts at the source journal's currently committed sequence
on its first successful check; existing candidates are deliberately not
backfilled. The observer persists source cursor, anchor fingerprints, score
inputs, independent baseline/filtered decisions, pending observations and
resolved outcomes in `shadow-forward-RESEARCH-NAME.sqlite` in the existing
automation work directory. It is a separate ledger, not the recording or
paper database. Changing the evidence settings or recording source requires
a new campaign name. Do not delete old ledgers to bypass the check. Changing
the interval alone is operational and does not change campaign identity.
A restarted observer catches up new records in bounded batches (256);
the report displays backlog and source book recency. The ledger caps each
campaign at 50,000 candidate observations. A truncated or changed source
checkpoint fails closed. Checkpoints detect anchor changes, not complete
market data integrity.

Each policy applies its own fixed conservative overlap embargo; the
filter rejects unavailable scores and scores below the reviewed threshold.
A candidate may briefly await its immediately following same-receipt
intelligence commit; after five seconds a missing score remains unavailable.
A shared quote observation resolves once for any policy that attempted
that candidate, without duplicate simulated P&L. Completed observations
can resolve early; unfinished paths are pending until the full horizon plus
quote gap allowance, when unresolved paths are censored. Reset, freshness,
quote-gap and source timestamp checks reuse quality validation. No P&L is
assigned to unresolved observations. A local read-only transaction pins
each source batch and the ledger commit is atomic. A report publication
failure can be recovered from the ledger on the next check.

After reviewing the updated local config, restart the automation supervisor
through the normal deployment flow. The optional `shadow` service runs
independently of scheduled backup/research jobs. For a manual single
observation pass (never concurrently with an active observer):

```sh
python v3/forward_shadow.py --config v3/automation.local.json
```

Use the existing work directory initialized by the supervisor. The writer
lease prevents cooperating concurrent passes. The dashboard automatically
reads `forward-shadow.json` and shows the campaign, source checkpoint,
pending/completed/censored outcomes, baseline/filtered means and totals,
missed positive and avoided negative baseline signals, newly admitted
opportunities and recent IST signal days including a seven-day rolling
summary, previous seven-day score/regime mix, and descriptive lower-mean
flags comparing filtered versus baseline and the previous week. Flags require
at least 20 completed observations per compared policy/window and at most
10% pending-plus-censored attempts, and never change the threshold. Saved reports become stale; the dashboard never treats an absent
report as zero performance. Standalone API accepts `--forward-shadow-report`.
The report is provisional and refreshed atomically; the SQLite ledger
retains the evidence. Existing recording-backup jobs back up the recording
and paper journals, not the new shadow ledger; preserve the shadow ledger
separately if it is needed for campaign continuity. The results are
quote-only research observations, not actual fills or portfolio returns.

### Shadow threshold rolling walk-forward (offline)

`shadow_walk_forward.py` extends the single-split shadow threshold study
to 2–24 chronological full holdouts. Reuse a reviewed
`shadow_filter.example.json`-style plan. Prespecify start/end UTC epoch
bounds, development length, holdout length, and extra cost beyond spread
before inspecting any results. For example, a 2-day development and 1-day
holdout cadence (illustrative only):

```sh
python v3/shadow_walk_forward.py --config v3/automation.local.json --plan v3/shadow_filter.example.json --start START_EPOCH --end END_EPOCH --train-seconds 172800 --test-seconds 86400 --cost-points REVIEWED_COST
```

The development interval rolls by the holdout interval; earlier holdouts
may enter later development only once their full label horizon is before
the later cutoff. Every holdout is disjoint. Both partitions purge boundary-
crossing labels, and each actual policy independently filters before its
overlap embargo. Each fold freezes its development-selected threshold (or
baseline fallback), and evaluates only that selection and baseline in the
next holdout. Quote outcomes are cached lazily from one pinned read-only
recording, never reconstructed from later market events, and reset/gap
censoring follows the single-split study. Trailing incomplete windows are
excluded and reported. Limits: 31 days, 2000 recorded candidates, 24 folds.
The horizon defaults to 3600 seconds and max quote gap to 5 seconds.

The saved report displays fold-level thresholds, development comparisons,
holdout evidence, selection frequencies and changes, threshold-only
improvement/deterioration counts, and pooled holdout results by model,
directional regime and volatility. Group metrics attribute actual policy
decisions (not separately embargoed group replays) and unscored regime
labels remain unknown. Pooled means are completed-count weighted and totals
descriptive; the two policies may attempt different candidates. Incomplete
evidence is retained, not hidden; the mean of fold differences is available
only if all fold evidence gates pass. `--min-evidence-folds` requires at least
two sufficient folds and threshold-only sufficiency is reported separately
from baseline fallback. These are evidence counts, not a qualification
decision. Threshold selection frequencies are descriptive, not a
post-holdout selection rule. No final threshold, probability, strategy
change or live trading authorization is produced.

The default saved output is `shadow-walk-forward.json` in the automation
work directory. Choose a new `--out` for another study. Alternatively
`--db BACKUP.sqlite --symbol XAUTUSD --out NEW_REPORT.json` replaces config
mode. The dashboard accepts `--shadow-walk-forward-report` or uses the
default work directory report. View Offline research → Shadow threshold ·
rolling walk-forward. No automatic research runs or live/forward campaign
changes are introduced by this feature.

### Strategy allocation research (offline, rolling)

`strategy_allocation.py` compares prespecified model combinations and optional
model-specific regime allowlists against the unfiltered recorded-candidate
baseline. Copy and review `strategy_allocation.example.json` before viewing
outcomes; model rules with `null` permit any regime (including unavailable
regime evidence), while explicit lists require verified causal regime evidence.
The example is a research hypothesis, not a recommended live allocation.

```powershell
.\.jewels-venv\Scripts\python.exe v3/strategy_allocation.py --config v3/automation.local.json --plan v3/strategy_allocation.example.json --start START_EPOCH --end END_EPOCH --train-seconds 172800 --test-seconds 86400 --cost-points REVIEWED_COST
```

Use UTC epoch seconds and an explicit reviewed extra round-trip cost in price
points; require 2–24 complete holdouts, at most 31 days and 2,000 candidate
records. A single shared exposure slot per policy admits the first eligible
candidate in recorded sequence order and reserves the full label horizon plus
gap buffer, even if its outcome is censored or closes earlier. Separate blocked
same-model, cross-model same-side and opposite-direction counts refer to signals
that passed the policy gate but overlapped that slot. No simultaneous positions,
capital weights, leverage, position sizing or execution is simulated.

Select by development-only minimum outcomes, censor and retention gates, positive
mean improvement and total improvement versus baseline. Freeze the selected
allocation (or baseline fallback) before holdout replay. Exact development ties
are broken by allocation name after mean and total net points. Earlier holdouts may
enter subsequent development once their entire label horizon fits; boundary
purging excludes unavailable labels. Standalone model comparison and Pearson
correlation run on development only, pairing buckets with completed outcomes
on both sides, dropping any bucket with a censored attempt and partial final
buckets. At least three paired buckets and nonconstant totals are required.
Correlation is descriptive and not used to select allocations.

Pooled holdout attribution uses actual combined-policy decisions rather than
independently adding overlapping model simulations. Differences are unpaired
completed price-point totals, not account returns, and may be incomplete.
Feed interruptions censor quote outcomes; execution and completeness remain
unverified. The default report is `strategy-allocation.json` in the configured
work directory; `--db` requires explicit `--out`. The report never overwrites an
existing file. Dashboard: Offline research → Strategy allocation · rolling
research, or GET `/strategy-allocation` (optional API
`--strategy-allocation-report`). The reader recomputes report metrics from
compact evidence, not independent verification of the original recording.

### Portfolio risk simulation (fixed offline scenarios)

`portfolio_risk.py` uses recorded candidates and reset/gap-aware quote labels
to compare fixed hypothetical account-risk scenarios. Review and copy
`portfolio_risk.example.json` before looking at outcomes. The example account
units, linear point value, quantity steps, limits and rules are synthetic;
they are **not** Delta contract specifications or live recommendations.
No scenario is ranked, optimized or promoted. An optional common `rules`
allowlist uses the same model/regime semantics as strategy allocation.

```powershell
.\.jewels-venv\Scripts\python.exe v3/portfolio_risk.py --config v3/automation.local.json --plan v3/portfolio_risk.example.json --start START_EPOCH --end END_EPOCH --cost-points REVIEWED_COST
```

Use explicit UTC epoch bounds (at most 31 days and 2,000 candidates) and
reviewed per-unit round-trip extra cost in price points. Each scenario begins
with its own initial equity. Position size floors the minimum of risk budget,
remaining IST-day loss budget, remaining peak-to-closed-equity drawdown budget,
reference notional cap and maximum quantity to the declared quantity step.
Risk per unit uses reference stop distance plus extra cost, times linear point
value; notional is reference price times point value times quantity. These are
reference estimates, not a margin or liquidity model. Gaps and stop overshoots
can exceed estimated limits and are counted separately.

One exposure is reserved globally per scenario until the full outcome deadline,
including after an early simulated exit; only then is its realized net applied
to equity and loss limits. No new exposure crosses IST midnight or study end.
Daily loss and streak locks reset only on the next IST candidate day
(the peak-to-closed-equity drawdown halt is permanent). Zero or positive net
resets the consecutive loss count. Daily loss is relative to day-start equity;
profits do not expand the sizing budget. A censored attempt permanently halts
the scenario, with null final equity/return rather than an assumed loss or win.
The known realized curve and drawdown remain prefix-only, not worst-case
mark-to-market. No candidate days are not represented as verified flat days.
All results are unpaired, descriptive and conditional on recorded opportunities;
there is no holdout selection, no capital verification, no actual fills,
margin, liquidation, or live trading authorization.

Default output: `portfolio-risk.json` in the configured work directory
(`--db` requires explicit `--out`); no overwrite. Dashboard: Offline research →
Portfolio risk · scenario simulation; GET `/portfolio-risk` or optional API
`--portfolio-risk-report`. Reader recomputes results from stored compact
evidence, not original database verification. Per-candidate decisions remain
in the saved report.

### Automated candidate research pipeline (opt-in)

The existing supervisor can schedule five candidate-based studies together:
quality validation, shadow threshold comparison, rolling shadow threshold,
rolling strategy allocation, and portfolio risk. Other replay, stress and
execution-feasibility reports retain their existing manual/configured workflows.
The new job is **disabled by default**. To enable it, copy the JSON object in
`research_pipeline.example.json` into the top-level `"research_pipeline"`
field of your `automation.local.json` (replace null). Review every setting,
especially cost, data minimums, portfolio hypothetical account assumptions,
contract point value and quantity constraints. The example is not a live risk
configuration. The entire inline plan participates in launcher configuration
identity; restart deliberately after changes.

```powershell
.\.jewels-venv\Scripts\python.exe v3/automation.py --config v3/automation.local.json --plan
```

The example checks hourly for a lagged completed UTC-day boundary, studying
seven days with a three-day initial development window and daily holdouts.
The job preflights observed book span (not continuity), candidate counts,
unique valid and verified scored candidate counts and bounded snapshot size.
It waits without copying until those minima are met. A preflight block (e.g.
candidate or disk size cap) is retried at the next scheduled interval. It
uses one pinned SQLite read transaction and one transient standalone copy,
verified by integrity, source sequence prefix and digest. All five studies
use that copy and frozen settings, never the live ledger. Censored observations
and each study's own evidence minima still apply; report presence does not
mean evidence sufficient.

One finite job runs at a time alongside the existing supervisor's other
jobs, with no paper/live changes. Failures retry on subsequent scheduled
checks up to `max_attempts` per window; incomplete or failed batches never
replace the latest complete publication. The next fixed window resets the
retry budget. A completed window is not recomputed unless its published files
fail integrity. Temporary snapshots are removed on normal completion/failure;
an abrupt process kill can leave a .pending directory for operator inspection.
The snapshot limit is explicit; storage remains an operational consideration.

Reports are stored immutably under `<work_dir>/candidate-research/run-…`,
with a manifest, hashes and fixed paths. Status contains up to 30 recent
successful entries for the current configuration identity. Older archived
directories are not automatically deleted. A new configuration identity
does not use the previous identity's managed reports. Existing root-level
manual reports are untouched and remain the fallback if no valid managed
report is available. Explicit API report paths override managed reporting.

After the launcher has initialized its work directory, a one-shot manual
check is available (the same writer lease prevents concurrent runs):

```powershell
.\.jewels-venv\Scripts\python.exe v3/automation_jobs.py --config v3/automation.local.json research-pipeline
```

Dashboard: Offline research → Automated research · evidence status; API
`GET /research-pipeline`. The panel shows the current attempt, wait/failure
reason, freshness of the latest successful batch, separate evidence checks
and descriptive window history. Overlapping windows must not be summed.
No aggregate trading qualification, signal changes, or execution authority
is granted.

### Unified system research qualification (opt-in, no trading authority)

This is a separate qualification layer over the five automated candidate
research studies and a **new, prospective** score-filter shadow campaign.
The legacy bundle/paper qualification remains unchanged. It never starts
paper, changes signal settings, or enables exchange execution.

1. Generate a successful candidate-research batch with the updated pipeline.
   Review its immutable `candidate-research/run-…/manifest.json` and individual
   reports. The new manifest includes the recording-contract identity and
   pinned source-event fingerprint. Older batches without these fields are
   insufficient and must be regenerated in a new window (do not edit them).
2. Copy `system_qualification.example.json` into the top-level
   `system_qualification` field of `automation.local.json`. Replace the
   placeholder run ID and SHA-256 with the exact reviewed archive and hash:

   ```powershell
   (Get-FileHash "PATH_TO_REVIEWED_MANIFEST.json" -Algorithm SHA256).Hash.ToLower()
   ```

   Review all example thresholds and named portfolio scenario before the
   prospective campaign. Set a **new** unique `shadow.campaign`, with
   `shadow.threshold` equal to the archived development-selected nonbaseline
   threshold and matching horizon, max_gap and cost_points. The qualification
   criteria and reference are bound to the campaign identity; editing them
   requires a new campaign. Reusing an existing campaign cannot silently attach
   new criteria to its prior results. Restart the launcher deliberately.
3. Inspect the current research-only result without starting any service:

   ```powershell
   .\.jewels-venv\Scripts\python.exe v3/system_qualification.py --config v3/automation.local.json
   ```

The supervisor also saves periodic current evaluations to
`system-qualification.json`. The configured dashboard GET
`/system-qualification` recomputes against verified inputs rather than
trusting a historical pass from the saved file. It checks archive digest,
manifests, five report readers, fixed window and source checkpoint; the
archive must be completed before the new campaign starts with a compatible
sequence prefix. A stale forward report, backlog, stale source quote, policy
mismatch, adverse performance or excessive drift blocks manual review.
Minimum completed counts and missing inputs are explicit insufficient gates.
The historical target fraction uses all attempts as the denominator, not
a statistical confidence bound. Forward includes pending and censored in
the unresolved fraction and conservative target denominator. The last seven
IST receipt days and preceding seven are descriptive, not independent
samples. Per-model results attribute the fixed global embargo's actual
attempts rather than independently replaying overlapping signals. Reports
from older shadow versions without model totals cannot satisfy model gates.

Rolling threshold, allocation and a predeclared portfolio scenario are
separate corroborating evidence checks; forward comparison is only for the
fixed archived threshold. The package does not establish statistical
significance, fill feasibility or mark-to-market risk. Passing all criteria
means eligible for **manual paper review only**, never paper readiness or
execution authorization. The dashboard reevaluates on each refresh and
can revert from pass to disqualified or waiting. No historical pass is
latched, and the saved evaluation is a snapshot, not authority.

### Paper execution reconciliation (read-only)

The research dashboard includes a **Paper execution reconciliation** panel
and GET `/paper-execution-review`. When the existing launcher is in research-only
mode, the recording journal has no supervised paper evidence and the panel
waits. If paper mode has already been separately configured and approved, the
dashboard uses that existing journal; this feature does not enable it.

Run the same check on an existing journal without starting services:

```powershell
.\.jewels-venv\Scripts\python.exe v3/paper_execution_review.py --db PATH_TO_PAPER_JOURNAL.sqlite --symbol XAUTUSD
```

The reviewer reads one SQLite snapshot, verifies source book matching,
recomputes snapshot fills, checks configured tick and quantity step, verifies
entry and exit latency assumptions, reconciles partial exit leg quantities,
recalculates realized costs and P&L, and compares recovered positions against
the supervisor's recorded state. New sessions include the modeled contract
assumptions and new entries include queue/ready timestamps. Old journals without
those fields cannot satisfy the evidence check; no historical fields are
invented. The configured point value and size constraints remain operator
assumptions, not independent exchange contract certification.

Blocking issues include inconsistent fills, risk approvals, exit triggers,
quantity or P&L, interrupted exposure, halted supervision and stale heartbeats.
Unresolved positions, missing timing evidence, fewer than 20 closed simulations
or no partial exit example remain insufficient. These deliberately conservative
minimums are engineering review criteria, not profitability or statistical
significance thresholds. A manual review result never authorizes orders.
Quote age and simulated queue/exit wait are not network latency; snapshot
slippage excludes queue position, hidden depth, exchange acknowledgement and
actual fill uncertainty. Account equity is realized only, not mark-to-market.
The result does not establish feed completeness, actual exchange reconciliation,
or live execution readiness.

### Synthetic paper operational acceptance

Run the installed paper runtime through an isolated deterministic engineering
suite (no exchange network, no recording or production paper database):

```powershell
.\.jewels-venv\Scripts\python.exe v3/paper_acceptance.py --out-dir paper-acceptance-check
```

The report contains 14 scenarios, including 24 accelerated synthetic day
sessions (24 closes, 8 partial exits, 23 clean restarts), flat and exposed
disconnects, silent quotes, entry/exit journal write failures, a failed
halt-marker write, daily loss and profit locks, cooldown, trade/loss streak
limits, spread/depth rejection, and exclusive writer lock recovery. A
synthetic gap deliberately exceeds the planned stop loss: the next entry
must be denied, not the loss retrospectively capped. The simulator now
also halts after an unclean flat restart, or a recovered halted heartbeat
or shutdown, even if the original halt-marker write failed. An existing
halt is never automatically cleared.

The suite returns nonzero on failure, and atomically writes
`paper-acceptance.json`. A report is stale after seven days or a change to
the V3 Python source fingerprint. Its successful status is an engineering
fixture result only, not a security signature, real-time soak, profitability
test, production contract validation, or actual exchange fill/latency proof.

For the existing initialized VM launcher, publish within its configured work
directory without enabling paper mode:

```powershell
.\.jewels-venv\Scripts\python.exe v3/automation_jobs.py --config v3/automation.local.json paper-acceptance
```

On Linux use the deployed virtual environment's Python instead. The
`/paper-acceptance` GET endpoint and dashboard read the fixed report path;
they never run scenarios in an HTTP request. For periodic execution, add
the following top-level field to the existing local automation JSON and
deliberately restart the launcher when convenient:

```json
"paper_acceptance": {"interval_seconds": 86400}
```

The schedule is optional (default null); allowed intervals are 3600 through
518400 seconds. The launcher serializes this job with other finite jobs.
No production market journal is opened by this suite even when explicitly
scheduled. The report does not establish actual VM availability or verify
the operator's local account/market configuration.

### Production observability and incidents

The launcher now starts a separate **observability** child by default. It
samples every 30 seconds without writing the recording or paper journal,
restarting services, starting a paper session, or sending orders. Existing
local configurations require no new field. To change the interval, add:

```json
"observability": {"interval_seconds": 30}
```

Allowed intervals are 10–300 seconds. Set the field to `null` to disable
the child. The launcher must be restarted deliberately to apply changes;
existing deployments are not remotely restarted by this feature.

In **System & daily reports**, the operational incidents panel shows
open/resolved/superseded incidents, detected severity, first/last observed
failure, repeated failed samples and recommended manual recovery actions.
The observer tracks stable symptoms (launcher, individual service, journal,
feed, reset, storage, paper supervisor/exposure, existing monitor alert).
It retains all open episodes and the 200 most recent closed episodes.
An unknown check does not clear an existing incident; a changed
configuration supersedes rather than falsely resolves prior episodes.
An episode is not a verified root cause or a guarantee about the
unobserved time between polls.

The observer opens journal snapshots in read-only mode, queries latest
reset-separated book/trade timestamps, and records at most 30 reset
boundaries per journal with the first qualifying subsequent book before
the next reset and the bracketed observed gap. It does not verify
payload completeness, actual outage duration, or exchange availability.
It detects stale/missing streams in recording-only mode as well as paper.
A stale trade stream may reflect quiet markets, not necessarily a failure.

The storage panel displays logical database bytes, main-file/WAL size,
logical size change between compatible samples, free volumes, and
best-effort host load/RAM on platforms supporting these metrics. Low
free disk is flagged below 1 GiB or 5%, and critical below 256 MiB or 1%.
No data is deleted and no checkpoint is forced. Host metrics may be
unavailable on Windows; there is no new native or Python dependency.

Daily health scores (14 recent **UTC** sample days) count healthy
infrastructure checks divided by all sampled infrastructure checks,
including unknowns. Individual monitor alert codes are excluded from
the score denominator and remain visible in the incident list. Service
running counts are sampled launcher reports, not measured uptime or
independent process verification. Missing samples never imply uptime.

The report is atomically persisted in the configured work directory as
`observability.json`; GET `/observability` reads that file only. It marks
the report stale after three sample intervals (minimum 60 seconds),
or rejects an incompatible configuration. The observer uses a dedicated
writer lease and declines to overwrite invalid report history. Inspect
its local log if the report becomes invalid or stale; restore verified
history or choose a new managed work directory deliberately. Existing
Telegram behavior is unchanged; incidents are local dashboard alerts.

With the launcher already initialized, a single sample can be taken
when the observer child is **not** running:

```powershell
.\.jewels-venv\Scripts\python.exe v3/observability.py --config v3/automation.local.json
```

All metrics remain research/operational evidence only; execution stays
disabled. Daily paper continuity also treats a persisted halted heartbeat
or halted shutdown as durable halt evidence even if a dedicated halt
marker was unavailable.

### Dashboard access protection

The dashboard still binds only to `127.0.0.1`. **Local-only mode is not
authentication**: a publicly forwarded loopback port can expose all reports
and ledger data. Do not expose the existing unauthenticated dashboard
through a public URL. For remote access prefer a private SSH forward or an
identity-protected HTTPS reverse proxy/tunnel. Quick Tunnels are intended
for development, not production (see the Cloudflare Quick Tunnels docs).

Enable the optional application password by adding the following top-level
field to the existing local automation configuration:

```json
"dashboard_auth": "basic"
```

In the environment which starts the launcher, set the username and a strong,
random 24–256 character printable ASCII password. Never commit them or put
them into JSON, URL query strings, CLI arguments, screenshots or chat.
For PowerShell, a prompt avoids typing the secret into shell history:

```powershell
$env:JEWELS_DASHBOARD_USERNAME = "operator"
$env:JEWELS_DASHBOARD_PASSWORD = ([System.Net.NetworkCredential]::new("", (Read-Host "Dashboard password" -AsSecureString))).Password
```

On Bash, use `export JEWELS_DASHBOARD_USERNAME=operator` and
`read -rsp 'Dashboard password: ' JEWELS_DASHBOARD_PASSWORD; echo; export JEWELS_DASHBOARD_PASSWORD`.
Use your host's restricted secret/service environment for an unattended
launcher. Restart deliberately from that environment. The dashboard refuses
to start in protected mode without valid environment credentials; other
recording services can continue. The current default is `"local_only"`
for backward compatibility; changing the configuration is required to
enable auth. For a standalone API use `--require-auth`.

All existing GET routes, including assets, health and reports, require the
same Basic credential when enabled. Credentials are not passed to recorder,
monitor, or job children, and request targets are omitted from access logs.
Browser Basic authentication is not transport encryption, MFA, a complete
rate limiter, or identity-aware access control. Keep the port private,
enforce HTTPS for remote clients at the approved proxy, and apply edge
access controls/rate limits. Do not expose the raw dashboard HTTP port to
the internet. The status panel reports the actual application auth mode
and does not claim that the tunnel, VM firewall, TLS or upstream identity
policy has been verified.

### Disaster recovery and isolated restores

Existing backups now verify the event count and first/last sequence before
publication. Run a full-integrity and exact-byte restore drill against the
most recently named managed backup per configured journal:

```powershell
.\.jewels-venv\Scripts\python.exe v3/disaster_recovery.py --config v3/automation.local.json drill
```

This requires an initialized launcher work directory and backups. It
validates identity, manifest/hash, full SQLite integrity and event bounds,
copies into temporary storage under the work volume, verifies the copy and
removes only its own temporary files. It does not open any production
journal for writing, change a supervisor halt, or start a new feed.
An invalid latest backup blocks the drill; it never silently falls back.
Missing, empty, too-old or damaged backups cannot pass. A saved verification
may expire; the dashboard and `/disaster-recovery` expose the status.

To automate drills, opt in to a finite daily job (requires the existing
backup configuration, and enough free space for a temporary full copy):

```json
"recovery": {"interval_seconds": 86400, "max_backup_age_seconds": 172800}
```

The default is disabled to avoid unrequested extra disk I/O; the backup
age above is an operator-reviewable engineering threshold. The job returns
nonzero on any blocked drill. Manual drills and scheduled drills share a
writer lease. Backup age is not a guaranteed recovery point objective.
Separate role backups may be taken at different times.

Export a selected verified recording backup into a **new** directory
outside the production work directory:

```powershell
.\.jewels-venv\Scripts\python.exe v3/disaster_recovery.py --config v3/automation.local.json restore --role recording --out recovered-recording
```

Optionally provide the exact managed `--backup-name` for a deliberate older
snapshot. No existing directory or production journal is overwritten.
The exported SQLite file and restore manifest are suitable for offline
inspection only. Keep the original journals and verified backups; never
silently start paper trading from a restored ledger or reset a durable
halt. Promoting a restored recording requires explicit maintenance,
review of actual data loss/gaps, and matching configuration.

To inspect an exact code rollback revision without changing the checkout:

```powershell
.\.jewels-venv\Scripts\python.exe v3/deployment.py rollback-plan --commit FULL_COMMIT_SHA
```

The command verifies the local revision and tracked working-tree status
and returns a manual rollback checklist. It performs no checkout, reset,
process stop or database replacement. Before any rollback, confirm a clean
shutdown, preserve the verified journal and local configuration, rehearse
the target in an isolated checkout, and assess configuration/schema
compatibility. The actual VM, backup media, off-host replication,
credential storage, recovery timing and remote access policies require
operator-side verification.

### Build-bound release qualification and local recording readiness

The production view now includes a **Release readiness** panel. It is a
separate engineering review, not a trading readiness gate. The dashboard
re-evaluates the local evidence on request without running expensive
research replay, restore drills or synthetic suites in the HTTP request.

On the initialized VM, after pulling the reviewed revision, run:

```powershell
.\.jewels-venv\Scripts\python.exe v3/release_qualification.py --config v3/automation.local.json certify
```

The certificate executes four isolated stages on the installed code:
the existing 65-minute accelerated integrated release fixture, all 14 paper
fault scenarios, protected HTTP route checks using an ephemeral synthetic
credential, and a full isolated synthetic backup/restore check. Temporary
fixtures are deleted afterward. The certificate is saved atomically to
`release-certificate.json` under the initialized work directory. It binds
the exact V3 Python files (including tests), required dashboard assets and
requirements file to the current automation configuration ID. Credentials
and actual market journal contents are not included. A failed stage or
source change cannot pass; a shortened fixture (less than 3900 simulated
seconds) is insufficient. The certificate expires after seven days and
must be rerun after code/config changes. This local source fingerprint is
not a signed attestation, full regression-suite proof, or remote deployment
proof.

Review the current criteria without starting or changing services:

```powershell
.\.jewels-venv\Scripts\python.exe v3/release_qualification.py --config v3/automation.local.json review --check-dashboard
```

The explicit dashboard check probes only the configured loopback port
when the matching launcher reports that service running, and uses the
existing environment credentials if needed. From the running dashboard,
the actual process's configured authentication mode is used instead.
If no dashboard port is configured that gate is omitted. Remote transport
and upstream access policy always remain unverified.

The local recording review requires the current build certificate,
fresh matching launcher and configured child states, healthy observer
sample, recent verified recovery drill with the reviewed backup still
retained, a completed previous UTC day of recording coverage at or above
90%, and application authentication when the dashboard is configured.
These are deliberately conservative engineering criteria, not statistical
or profitability thresholds. Coverage is bracketed observed evidence,
not exchange completeness or process uptime. New daily reports include
the automation configuration identity; old or different-configuration
reports cannot satisfy the criterion. Wait for a new completed reporting
day following a configuration change. The recovery gate confirms the
previously verified copy remains present; it does not rehash large backups
in the dashboard request.

The previously saved system qualification result is labeled saved
evidence and never authorizes paper. To explicitly re-evaluate an existing
paper journal read-only, add `--include-paper` to the CLI review. That
optional scan is not performed by the dashboard's release-readiness
endpoint. Actual market qualification remains a separate workflow.

A positive local review only makes the installed recording service
eligible for manual engineering review. VM availability, remote TLS,
operator credential storage, exchange availability, actual market
performance, paper/live execution, and deployment switching are not
verified or enabled by these checks.

### Market structure discovery (research-only)

The recording runtime independently evaluates the latest closed 1-minute
candle once per bar, using contiguous 1m/5m history and complete 15m/1h
aggregations. It journals `structure_scan` (including rejection reasons)
and non-executable `structure_candidate` events. The existing strategy and
paper-entry logic remain separate; the discovery scanner does not run inside
a paper runtime. Keep the independent recording service running alongside
any authorized paper research. No new configuration is required.

Version `structure-discovery-v1` implements explicit OHLC proxies rather
than discretionary chart annotations:

- Confirmed swing and equal-level pools (within three ticks), first-touch
  wick raids, displaced BOS/MSS, and a 12-bar consolidation proxy.
- Three-bar displacement FVG, inverse FVG, overlapping opposing gaps (BPR),
  last-opposite-candle order blocks and close-invalidated breakers.
- A subsequent directional zone retest; no same-formation-bar trigger.
- Liquidity-raid reversals, consolidation/raid reversals, aligned structure
  continuation and zone-flip retests. Stops lie outside the zone/raid;
  targets use the nearest untouched confirmed opposing pool with recorded
  candle coverage. Minimum estimated net reward/risk is 2 after extra cost.
- Fresh quote and spread gates; UTC time buckets are descriptive, not
  DST-adjusted exchange session labels. No inference of hidden stops,
  institutional activity or verified order fills.

Open **Signals → Analyse day → Market structure discovery** on the
dashboard, or use the existing authenticated dashboard endpoint:
`/structure-discovery?date=YYYY-MM-DD&cost_points=0`.
The report uses the recording database, IST observation date, first
strictly subsequent bid/ask, absolute structural levels, a 60-minute
forward horizon, and a five-second quote-gap/reset censor. It reports
target/stop/timeout/invalid-entry/pending/censored, net points, MFE/MAE
and scan-level rejection counts. Costs must be supplied realistically;
zero excludes additional fees/slippage. Overlapping hypotheses are not
portfolio performance. No live probabilities or execution are enabled.

Only observations recorded after deploying this version are available;
old journals are unchanged. This is a fixed-rule discovery baseline, not
proof of a profitable strategy or automatic identification of every
missed trade. Validate data completeness, then compare chronological
development and holdout samples before altering any active model.

### Historical opportunity and loss review

Run the offline review against the existing recording journal (no migration,
no paper or live permissions). The three dates are IST midnight boundaries:
start inclusive, chronological cutoff, end exclusive. Choose already
completed dates, up to 14 days per run.

From the repository root, with your existing automation configuration:

```powershell
python v3/opportunity_review.py --config v3/automation.local.json --start-date 2026-12-23 --cutoff-date 2026-12-24 --end-date 2026-12-25
```

Or run directly against an authorized recording DB with its actual tick
and estimated extra round-trip cost:

```bash
python v3/opportunity_review.py --db /path/to/recording.sqlite --symbol XAUTUSD --tick 0.01 --cost-points 0 --start-date 2026-12-23 --cutoff-date 2026-12-24 --end-date 2026-12-25 --output /path/to/automation-work/opportunity-review.json
```

The configuration form automatically writes `opportunity-review.json` to the
configured automation work directory. This is an atomic, separate JSON report;
the SQLite recording is opened read-only in one pinned transaction. The
dashboard endpoint `/opportunity-review` reads the saved report only.
Open **Signals → Historical opportunities and loss review**, choose
Development or Holdout, and reload the saved review. HTTP requests never
run the historical calculation. A new date window requires a new CLI run.

- Rebuilds the same discovery rules from closed candles acquired before each
  recorded intelligence decision, using the most recent already received
  book/quote, bounded warm-up and reset boundaries. No historical intelligence
  means no decision-based replay, not zero missed trades.
- Classifies discovery observations as same-side at decision, same-side
  recorded within the preceding 5 minutes, opposite-side at decision,
  no original candidate at decision, or unknown. Only known absence (no candidate at decision, no recent same-side
  recorded candidate) is counted as an absent setup. Later original decisions
  never change that classification. A separate retrospective five-minute
  annotation shows later same-side records or a truncated matching window. This does not prove the entire price move
  was missed or that an order would have filled.
- Replays original recorded candidates using their existing distance-rebased
  outcomes, and discovery candidates using their absolute structural levels.
  Positive/negative outcomes are after configured extra cost. Both use
  subsequent quotes, 60-minute horizon, five-second gap/reset censorship.
- Shows original recorded rejection reasons for absent discovery setups and
  loss group denominators by model, side, regime, volatility, structure bias
  and zone. Loss path labels distinguish stops before/after a favorable 1R,
  negative timeouts and costs eroding nonnegative gross outcomes. These are
  descriptive observations, not established causal explanations; original
  rejection reasons are not proof that relaxing a filter would recover a
  trade. Use the separate ablation diagnostics for isolated filter studies.
- Displays fixed, overlapping discovery rule subsets: all, raid reversals,
  estimated net reward/risk at least 3, and aligned 5m/15m. The same subsets
  are evaluated separately in development and holdout; no automatic
  selection or promotion. Candidates within the final 3610 seconds of either
  partition are purged before evaluating outcomes, even if an early target
  would be visible. A descriptive 30-complete-observation flag is not a
  statistical qualification. Overlapping hypotheses are not portfolio returns.
- Dashboard displays up to 100 relevant rows per partition; the full
  observation rows remain in the saved report. Absence of a saved report
  does not indicate a failed strategy.

Keep the recording service running. The report may be CPU/SQLite-read
intensive on a large journal; run on a copy or during lower load if desired.
No live probability, completeness certification, fill verification or
execution authority is introduced.

### Adaptive discovery qualification (offline proposal only)

After generating the full historical opportunity review, run:

```powershell
python v3/adaptive_qualification.py --config v3/automation.local.json
```

Or use `--review /path/to/opportunity-review.json --symbol XAUTUSD
--work-dir /path/to/automation-work`. The full saved report is required,
not the dashboard's truncated projection. The command writes a separate
`adaptive-qualification.json` and keeps immutable-by-convention experiment
copies in `adaptive-qualification-history/`. The recording, paper ledger,
strategy settings, and supervisor are untouched. No API request launches
the calculation. Open **Signals → Adaptive discovery qualification**.

This is fixed, deterministic learning from recorded candidate outcomes,
not an unconstrained AI optimizer. The three predeclared challenger subsets
are raid reversals, reference net reward/risk at least 3, and both 5m/15m
directional alignment. All are compared against **all discovery candidates**,
not against the three original active strategies, using the same schedule:

- The earliest discovery observation reserves a 3610-second window even
  when it is unresolved or a challenger skips it. Subsequent overlapping
  observations are excluded for both baseline and challenger; partition
  boundary purges occur before outcomes. This conservative comparison is
  not a simulation of independent re-entry or portfolio performance.
- Net points are normalized by realized structural risk plus configured
  extra cost. On the common completed baseline opportunities a challenger
  skip contributes zero, not an imputed trade. Pending, invalid-entry and
  censored rows are excluded from score calculations but counted by
  unresolved-rate gates.
- Both baseline and challenger must have at least 30 completed observations,
  at least three active IST days, and at most 10% unresolved observations.
  The challenger retains at least 25% of completed opportunities. It must
  have positive expectancy after a hypothetical 0.10R additional stress
  penalty per taken observation, at least 0.02R paired improvement per
  common completed opportunity before and after stress, and no worse
  descriptive cumulative-R drawdown. At least two thirds of active days
  must contribute positive improvement; removing any one day must leave
  positive improvement before and after stress.
- Only development comparisons are used to choose one challenger (best
  paired improvement, deterministic name tie-break). With no eligible
  challenger, holdout evaluation is skipped. The chosen rule is tested
  once on the later holdout using the identical gates; failure does not
  trigger a search for a different holdout winner.
- Source fingerprint, fixed plan, minimal evidence and all gate results
  are recorded. The dashboard recomputes scores from saved evidence and
  rejects inconsistent summaries. An identical source is idempotent.
  Different experiments cannot overlap a holdout previously evaluated
  in the same local history directory. Keep the history when deploying.
  This does not establish that external analysts have never inspected
  the historical holdout, nor is the local history tamper-proof.
- **Eligible for prospective shadow review** is the strongest result.
  It does not authorize paper orders, live orders, strategy promotion,
  or parameter changes. Insufficient evidence yields no proposal;
  holdout deterioration yields rejection. A separate prospective shadow
  test on genuinely new observations remains necessary.

These are conservative research thresholds and a hypothetical stress
assumption, not calibrated probabilities or verified market-data
completeness. Changing thresholds or policy definitions requires a new
version and independently reserved evaluation windows.

### Prospective adaptive shadow campaign

This independent watcher uses the **newly recorded** `structure_candidate`
and `structure_scan` journal events, not a retrospective replay. It is
available only after `adaptive_qualification.py` saves a result of
`eligible_for_prospective_shadow_review`.

From the repository root, using the existing recording configuration:

```powershell
python v3/adaptive_shadow.py --config v3/automation.local.json --start
python v3/adaptive_shadow.py --config v3/automation.local.json --watch
```

The first command freezes one qualified rule, its plan, source symbol/path,
tick, cost, activation timestamp, current journal sequence and checkpoint
fingerprint. The second refreshes the independent shadow state every minute
until the fixed 14-day campaign ends. Run it alongside, not instead of,
the existing recording service. To catch up once or restart the watcher:

```powershell
python v3/adaptive_shadow.py --config v3/automation.local.json --update
```

The recorder and paper ledger remain untouched. The watcher is explicitly
started rather than automatically authorized by the deployment supervisor.
It can catch up from committed journal records if it is stopped, provided
the source checkpoint remains intact. Keep `adaptive-shadow.json` and its
history directory in the configured work directory; do not delete them to
restart a failed test. The API reads the saved state only. Open
**Signals → Prospective adaptive shadow** and reload if necessary.

- Only post-activation receipts and closed-bar triggers qualify. Prior
  source records, late pre-activation history, and duplicate observations
  are excluded. Conflicting duplicates, source checkpoint changes,
  regressed clocks, or incompatible settings fail closed.
- The selected rule is frozen even if a later historical qualification
  changes. The common one-opportunity-per-3610-second schedule reserves
  the interval whether the challenger takes or skips the candidate. The
  final 3610 seconds of the campaign are purged. Outcomes use the first
  subsequent observed bid/ask, absolute structural stop and target, the
  existing one-hour horizon and five-second gap/reset censorship.
  Resolution is persisted only once its full forward window has elapsed;
  it is not rerun to improve an outcome.
- The same prespecified evidence gates, paired R-normalized comparison,
  stress penalty and day-stability checks apply. A separate conservative
  coverage gate requires at least 50% of expected calendar-minute scans
  to have no recorded warm-up, stale/wide-quote or structure-not-ready
  block. These scan counts are only recorded readiness evidence, not
  verified market completeness or exchange uptime.
- Dashboard metrics remain provisional until the fixed window ends.
  Only then can the result be `eligible_for_manual_research_review` or
  `completed_rejected`. Passing does not authorize paper orders, live
  trading, allocation changes, or automatic strategy promotion.
- Restarting `--start` while a campaign is active returns the same campaign.
  A completed campaign is immutable by convention; a different qualified
  report can start a new campaign after finalization, with the previous
  result archived in `adaptive-shadow-history/`. A qualification already
  used in the local archive cannot be reused. The local history and source
  fingerprints are not tamper-proof or proof that the historical
  qualification originated from a specific exchange feed.

The watcher reads the recording database in pinned read-only transactions
and writes an atomic separate research state under a local writer lease.
No active trading logic, configuration or journal schema changes.

### Research strategy governance and rollback

After a prospective adaptive shadow campaign finishes with
`eligible_for_manual_research_review`, inspect its final evidence before
explicitly approving a **research designation**, not a trading strategy:

```powershell
python v3/adaptive_shadow.py --config v3/automation.local.json --update
python v3/strategy_governance.py --config v3/automation.local.json --approve CAMPAIGN_ID --reason "Reviewed completed prospective evidence"
python v3/strategy_governance.py --config v3/automation.local.json --watch
```

Replace `CAMPAIGN_ID` with the full ID from the completed campaign report.
Run the watcher separately on the recorder host; it is not started by the
deployment supervisor in this version. Read the status or run one check with:

```powershell
python v3/strategy_governance.py --config v3/automation.local.json --status
python v3/strategy_governance.py --config v3/automation.local.json --monitor
```

**Signals → Research strategy governance** shows the current designation,
effective research rule, watcher freshness, monitoring metrics, suspension
reasons and audit history. The read-only endpoint is `/strategy-governance`.

- Approval requires the specified completed passing campaign, matching source
  settings and checkpoint fingerprints, evidence no more than seven days
  past its fixed end, a fresh recorded quote and an explicit review reason.
  The same campaign cannot be approved again in the local registry.
- Approval freezes the rule, assigns a version ID and begins a new,
  non-overlapping 14-day monitoring window at the current journal head.
  Passing a complete window archives its evidence and starts a fresh window.
- Monitoring updates every 60 seconds in watch mode. If a watcher check is
  more than 180 seconds old, the displayed effective research rule falls
  back to the unfiltered baseline, even before a suspension can be recorded.
- Source/settings failures, quotes older than 15 minutes, scans older than
  30 minutes, or a failed completed monitoring window cause suspension.
  Early statistical suspension uses mature observations only: at least 30
  observations for the unresolved/retention checks, and at least 30 completed
  observations in both arms across at least three days for negative stressed
  expectancy, negative paired improvement or drawdown deterioration.
  Thresholds are fixed by the research plan; they are not calibrated live
  risk limits.
- Suspension cannot automatically reactivate. To clear the designation, use
  the exact version ID shown in status and supply an explicit reason:

```powershell
python v3/strategy_governance.py --config v3/automation.local.json --rollback VERSION_ID --reason "Review completed; return to baseline"
```

The local `strategy-governance.json` stores hash-linked transition history,
archived shadow evidence and the current monitoring checkpoint. Keep it
with the research backups; do not delete it to bypass approval history.
Its archive is bounded (128 transitions, 64 MiB); if a bound is reached,
review and retain the history rather than bypassing the limit. Hashes
detect ordinary corruption but are not signatures or proof of full source
integrity. No changes are made to the recording database, active strategy,
paper queue, live order permissions, or deployment configuration. No live
probability or verified market-data completeness is claimed.

### Automated research lifecycle (opt-in)

The supervisor can now keep the research-only strategy monitoring and
adaptive shadow campaign running without separate terminals. It also schedules
a historical review and previous completed IST day intelligence report.

Add this **top-level** field to the existing local automation JSON:

```json
"research_lifecycle": {"enabled": true}
```

The example configuration leaves it `null` (disabled). Keep all other
site-specific settings, including the recording database path, tick and
cost assumptions. Stop/restart the supervisor normally after the config
change. Inspect the plan first:

```powershell
python v3/automation.py --config v3/automation.local.json --plan
python v3/research_lifecycle.py --config v3/automation.local.json --status
```

The plan now lists a `research_lifecycle` service and an hourly eligibility
check for the daily research job. The service uses a 60-second watchdog;
the heavy review is a separate finite supervisor job, so it does not block
governance monitoring. Both validate the launcher's pinned configuration ID.
Do not run a second manual shadow/governance watcher while this service is
enabled. Existing manual approval and rollback commands still work.

**Policy and cadence**

- Once per completed IST day, publish one immutable report to
  `research-lifecycle-days/YYYY-MM-DD.json`. The daily job checks whether
  there is a new eligible historical window. It uses the most recent
  completed Monday midnight IST as the exclusive end, seven development days
  and seven holdout days. It requires recorded data spanning the calendar
  window; span alone is not data completeness.
- The qualification history reserves locally tested holdouts. Already reviewed
  weeks and overlapping holdouts are skipped rather than searched for a more
  favorable split. No qualification runs while shadow is collecting, a
  research designation is active or suspended, or a completed passing
  campaign is awaiting manual review within its approval window.
- A fresh passing historical qualification can automatically start a new
  14-day prospective shadow campaign when a recent quote is present.
  A completed shadow pass always awaits explicit human approval; the
  automated lifecycle never invokes approval or rollback. After a suspended
  designation, manually review and roll it back before new qualification.
- Daily regime diagnostics use the last recorded intelligence classification
  per observed minute. A dominant-regime shift is flagged only if each of
  the two completed IST days has at least 120 known minutes and a unique
  dominant regime with at least 50% of known observations. This is an
  advisory alert, not an automatic strategy change or a claim about
  unobserved market periods.
- The existing governance gates continue to suspend a designation on data
  faults or performance deterioration. Watchdog failures publish fixed local
  alert codes and retry; a stale status is visible after 180 seconds.
  A failed daily review is recorded for that day and the next completed day
  is eligible for another attempt. Missed historical daily reports are not
  backfilled automatically.

**Signals → Automated research lifecycle** shows the watcher state,
qualification progress, effective research designation, last completed day
and regime counts. The read-only API is `/research-lifecycle`; the latest
watcher checkpoint is `research-lifecycle.json`. Local alerts appear in
the report, dashboard and supervisor service logs. No new Telegram delivery
is configured; retain the existing operations notification settings.
The local history, scope and sample gates are not verified live profitability.
No paper order, active strategy, live execution or allocation changes.

### Market context research and independent forward validation

Discovery candidates (and usable discovery scans) now carry a separate
`market-context-v1` record, without changing the structure-discovery
strategy, native candidate selection, paper queue or governance policy.
The recorded observation time is the context clock. Context contains:

- Closed 1m, 5m, 15m and 1h structure biases; gaps and unknown biases are not
  filled. Trend and volatility classifications use the existing causal
  closed-bar regime classifier (normal/compression/expansion).
- Fixed UTC time buckets 00–08, 08–13, 13–21 and 21–24. These are
  research buckets, **not** DST-adjusted London/New York opens.
- Displayed top-ten bid/ask imbalance from the same valid recent book quote
  (bid-heavy at +0.20 or more, ask-heavy at -0.20 or less). Missing depth
  remains unknown. This is displayed book pressure, not verified institutional
  activity, actual fills or hidden liquidity.
- Spread in configured exchange ticks (tight <=2, normal <=5, wide above 5).
  Thresholds are prespecified experimental categories, not fitted risk limits.

Historical opportunity review reconstructs the same context from bars and the
latest preceding recorded quote/book. It cannot use later receipts, even at
the same observation timestamp. Previously saved reviews that lack versioned
context cannot pass context qualification; rerun the historical opportunity
review using the current version and recorded source if needed.

The separate context research engine evaluates a fixed common opportunity
schedule with the existing modeled cost, R-normalization, unresolved, retention,
drawdown and stability gates. It reports development-only group counts and
mean R by model, side, session, higher-timeframe alignment, regime, volatility,
displayed liquidity and spread, including per-model context groups. Small
groups are explicitly flagged. It compares eleven prespecified filters
(including higher-timeframe and depth alignment, volatility, spread, and UTC
buckets), selects at most one on development, and evaluates only that rule on
the retrospective holdout. All selected common observations must have versioned
context; at least 80% must have known inputs for the tested rule. Unknown
inputs never satisfy a rule. Locally reused context holdouts are rejected.
Other research experiments may already have used those historical dates, so
this holdout is not claimed to be unseen.

**Run the context qualification and inspect the report:**

```powershell
python v3/context_research.py --config v3/automation.local.json --qualify
python v3/context_research.py --config v3/automation.local.json --status
```

This uses the existing full `opportunity-review.json` artifact under the
automation work directory. If the automated research lifecycle is enabled,
the daily review also runs context qualification from its latest eligible
saved review. No new retrospective windows are searched by the context job.

Only a historical pass (`eligible_for_context_forward_review`) permits a
manual prospective start:

```powershell
python v3/context_research.py --config v3/automation.local.json --start
python v3/context_research.py --config v3/automation.local.json --watch
```

When the lifecycle service is enabled, omit the separate `--watch` process;
the supervisor updates a manually started context campaign. Its independent
14-day campaign pins a fresh journal head and rule before outcomes arrive.
It shares the existing shadow collector's common schedule and quote outcome
implementation (the collector's internal carrier rule is not evaluated); the
context evaluator uses only its separately frozen context rule. It requires
the existing usable-scan coverage, context coverage and evidence gates and
cannot pass before the window ends. A pass is for manual research review
only: it is **not** eligible for the existing strategy governance approval.

The dashboard shows current recorded context and **Signals → Market context
research** for historical group observations, the selected holdout and
prospective evidence. The API `/context-research` is read-only. The local
artifacts `context-qualification.json`, `context-forward.json` and
corresponding history directories are separate from adaptive shadow and
governance. Preserve them for audit. Local fingerprints detect changes to
checkpoints but are not proof of complete feed integrity. No live probability
or verified profitability is claimed.

### Matched-entry position management intelligence

This complements the older account-level offline managed paper replay.
The new research module evaluates discovery candidates on **the same
simulated entry and recorded executable-side quote path**, so exit rules
do not change entry selection or consume different opportunity windows.
The fixed common schedule reserves the entire original outcome horizon
even when a managed arm exits early.

Six prespecified alternatives are compared with the original structural
stop and target:

- Half the hypothetical unit at 1R, then the original target/stop.
- Breakeven ratchet at 1R (entry price, not cost-adjusted breakeven).
- 1R trailing distance after 1R favorable movement.
- Half at 1R plus breakeven.
- Half at 1R plus a 1R trailing distance, with runner target capped at 2R.
- Confirmed causal one-minute swing stop after 1R, buffered by one tick.

R thresholds use original entry-to-stop distance. Reported net R divides
modeled net points by original risk plus configured cost. The runner cap
never extends the original structural target. All hypothetical arms use
the same next observed ask/bid entry, then the executable exit side.
A target/stop/timeout takes precedence over a partial exit, stop ratchets
only affect subsequent quotes, and missing/gapped quotes or feed resets
censor still-open arms. A crossing exits at the observed quote, not an
assumed threshold fill. The confirmed-swing helper only sees closed bars
recorded before the relevant quote, and cannot loosen the stop. Costs per
initial hypothetical unit are prorated across legs, equivalent to deducting
the fixed configured round-trip cost once.

This is **fractional-unit quote research**, not executable fill simulation:
no order latency, depth consumption, lot rounding, financing, or additional
per-order charges beyond the modeled cost. The existing depth-aware
`ManagedPaper` experiment remains separate. Giveback measures observed
peak-to-final hypothetical marked net R through each arm's exit, not
continuous market extrema. Early-exit better/worse counts compare completed
paired arms; they are not proof that a different exit could have been filled
live or a hindsight-optimal recommendation.

The historical engine uses the full saved `opportunity-review.json`.
It checks that the replayed fixed arm agrees with the recorded baseline
outcome and source settings; mismatches fail closed. Development compares
all six rules; only one selected rule receives holdout comparison. Each
comparison requires jointly complete pairs (unresolved arms are not
imputed), at least 30 pairs over three days, no more than 10% unresolved,
positive stressed expectancy and paired improvement, no worse observed
drawdown, and day stability. An extra 0.10R per managed observation stress
penalty is applied to the paired comparison. Locally reused position holdouts
are rejected, but other experiments may already have inspected those dates.

```powershell
python v3/position_research.py --config v3/automation.local.json --qualify
python v3/position_research.py --config v3/automation.local.json --status
```

The automated research lifecycle performs qualification in its daily
research job from the latest fresh saved opportunity review. Only a
historical pass (`eligible_for_position_forward_review`) permits a manual
new prospective campaign:

```powershell
python v3/position_research.py --config v3/automation.local.json --start
python v3/position_research.py --config v3/automation.local.json --watch
```

Omit the separate watcher when the lifecycle service is enabled. A
separate 14-day campaign freezes the selected rule and source checkpoint,
reuses the existing common schedule collector for fixed outcomes, and
evaluates the alternative only after each original horizon matures.
The collector's internal carrier rule is not used for the position decision.
The campaign cannot pass early, requires at least 50% usable recorded
scan coverage, and never grants governance approval or any execution
authority.

Dashboard: **Signals → Position management research**. The read-only API
is `/position-research`. Keep `position-qualification.json`,
`position-forward.json` and their history directories for audit.
Local fingerprints are checkpoint checks, not proof of complete feed
integrity. No active strategy, paper queue, allocation, or live execution
changes and no verified profitability.

### Depth-aware execution feasibility (research only)

After a finalized position-management forward campaign, use a **separate, explicit**
execution plan to investigate whether the same candidates survive displayed-depth
VWAP, lot increments, modeled latency, fees and partial fills. Copy
`depth_research.example.json` to a local plan. Its example numbers are illustrative,
not contract specifications, exchange fees or recommended order sizing. Verify the
actual linear quote settlement, book quantity units, quantity step and minimum
quantity; record your independently chosen research quantity and cost/latency
assumptions before setting the three verification flags to true. The plan is then
locked to that position campaign; no size or fee optimization on the same evidence.

```powershell
.\.jewels-venv\Scripts\python.exe v3/depth_research.py --config v3/automation.local.json --review --plan v3/depth_research.local.json
.\.jewels-venv\Scripts\python.exe v3/depth_research.py --config v3/automation.local.json --status
# Only if the review passes, explicitly start a disjoint 14-day campaign:
.\.jewels-venv\Scripts\python.exe v3/depth_research.py --config v3/automation.local.json --start
```

The lifecycle watcher updates a manually started depth campaign; alternatively use
`--watch` (or `--update` for a single check). Reports remain in the work directory
(`depth-research.json`, `depth-forward.json` and campaign archives). The read-only
`/depth-research` endpoint and Signals panel show review and forward evidence.

The same hypothetical entry is shared by fixed and selected management arms.
Entry is modeled at the first eligible valid depth snapshot after latency, with
remaining entry quantity canceled. An entry fails if its depth-adjusted structural
reward/risk is below 2. Terminal exit triggers latch across subsequent eligible
snapshots until the remainder is filled or evidence becomes invalid. Partial
lot incompatibility, feed resets, stale or invalid books, missing depth and
unresolved exposure are explicit. Net points are per requested unit and incomplete
returns are never treated as zero or completed P&L. Gates require at least 30 complete
pairs across 3 days, at least 90% full entry, at most 10% unresolved pairs, compatible
partial lots, positive stressed expectancy, improvement, drawdown and daily stability;
forward additionally requires usable scan coverage.

This is a displayed-snapshot counterfactual, not an exchange execution emulator:
queue position, competing orders, replenishment, network/venue latency, funding,
taxes and actual fills are not established. No paper or live order path, governance
designation, probability estimate or automatic promotion is changed.

### Operational execution readiness observations (research only)

The existing opt-in research lifecycle checks the operational report once per
watchdog tick, after updating the manually started depth forward campaign. It does
not start the depth experiment, change the trading rules, approve governance,
allocate capital, or authorize paper/live execution. Run an independent check or
read the persisted report:

```powershell
.\.jewels-venv\Scripts\python.exe v3/execution_readiness.py --config v3/automation.local.json --check
.\.jewels-venv\Scripts\python.exe v3/execution_readiness.py --config v3/automation.local.json --status
```

Use `--watch` only if the lifecycle is not already running. Read-only route:
`/execution-readiness`; dashboard: Signals → Execution readiness observations.

The check uses the frozen execution plan and pinned forward-campaign recording,
two adjacent five-minute receipt-time windows pinned as of the check (newer
appends are ignored), and the last seven calendar days
of evaluated prospective candidates (not the last seven active trading days).
It requires at least 30 valid snapshots per book window, 95% valid books,
unbroken coverage within the locked gap limit, no resets/quote-only observations,
and at least 90% full displayed depth in both directions for the locked research
quantity. It compares median spread, p95 source timestamp age and p95 snapshot
slippage against the preceding window, using fixed multiplicative **and**
absolute deterioration margins. Windows are bounded to 4,000 relevant events;
overflow fails coverage rather than silently sampling a partial window.

Recent performance is compared with the locked retrospective depth reference;
at least ten complete pairs across two days are required before return
deterioration comparisons. Entry and unresolved-pair rates are checked with at
least ten recent candidates, including when none completed. Checks cover recent stressed return, improvement,
entry fill rate, unresolved pairs, slippage, exit delay, and unresolved modeled
exposure over the full forward campaign. Causal recorded market context is used
for descriptive regime breakdowns; missing or invalid context is unknown.
Recent diagnostic rows identify modeled entry failures, unresolved exposure,
nonpositive outcomes and quote-positive signals that degraded under depth.

The monitor publishes `execution-readiness.json` atomically, marks reports older
than three minutes stale, refuses changed source checkpoints, and replaces
previous successful observations with attention on evidence failure. A finalized
passing depth campaign, adequate recent evidence, known regime coverage, and
all diagnostic gates are needed for `research_observations_passed`. Sparse recent
signals can keep this status pending even if the older forward campaign passed.
Thresholds are diagnostic defaults, not statistically validated rules. Receipt
age is not actual order round-trip latency; displayed depth cannot establish
queue position, fills, liquidity replenishment or realized trade profitability.
Both paper and live readiness flags remain false even on a passed report.

### Daily and weekly trade post-mortem / paper calibration

The opt-in research lifecycle's hourly daily-review job publishes a mature-day
post-mortem independently of the immutable historical qualification report. It
uses the last **completed IST day with a full 3,610-second follow-up window**,
and a trailing seven-calendar-day cohort ending on that day. Manually run:

```powershell
.\.jewels-venv\Scripts\python.exe v3/trade_postmortem.py --config v3/automation.local.json --check
.\.jewels-venv\Scripts\python.exe v3/trade_postmortem.py --config v3/automation.local.json --status
.\.jewels-venv\Scripts\python.exe v3/trade_postmortem.py --config v3/automation.local.json --check --date 2026-12-24
```

The latest mature report is `trade-postmortem.json`; dated snapshots are in
`trade-postmortem-days/YYYY-MM-DD.json`. A historical request does not replace the
latest dashboard report. The read-only endpoint is `/trade-postmortem` on the
Signals view. No paper configuration is needed for the recording-only analysis.

Regular and structure candidates in the recorder have hypothetical quote
outcomes based on the first subsequent receipt, absolute stop/target, a 2:1
minimum net reward/risk and the recording cost assumption. Paper signals are
instead assessed only within the separate supervised paper ledger, using its
recorded session cost. They are matched by the exact runtime candidate identity,
causal ordering, unchanged levels, validated risk approval and reconciled ledger
fills; matching is never based on similar timestamps across journals.
Duplicate identities are excluded from return summaries. Cost or entry timing
that cannot be verified precludes a paired comparison. Risk-denied positive
reference outcomes are not necessarily mistakes; candidates with no recorded
attempt have unknown reasons. Research-positive signals are not missed paper
trades. Unlinked entries, unverified ledgers and censored reference paths stay
explicit rather than receiving invented outcomes.

The report compares net points, adverse entry and exit price differences,
recorded simulated wait times and weighted exit slippage, including partial
exits. On a contiguous paper holding path it calculates top-of-book favorable
and adverse price excursions and peak-to-weighted-exit difference; these
are price observations, **not** marked-to-market returns for partially closed
positions. The daily/weekly aggregates, model/regime and diagnostic counts are
descriptive, not independent samples or portfolio backtests. Evidence is pinned
to the cohort cutoff; subsequently received exits are not credited within that
snapshot. Caps on candidates, path events and detailed examples are explicit;
a capped source is unavailable or censored rather than silently truncated.

No actual exchange fills, causal explanations, profitability, capital
allocation, live/paper execution readiness, or automatic strategy changes are
established by this report.

### Adaptive strategy improvement research (adverse conditions)

The research lifecycle's daily job evaluates a **fixed 14-day IST calendar
development block**, anchored to Monday fortnight boundaries (not a movable
last-N-trades window), only when the journal spans the whole block. It uses
native recorded `structure_candidate` and `structure_scan` events, never
reconstructs missed signals, and reserves the same non-overlapping opportunity
schedule before observing quote outcomes. Both development weeks must have at
least 50% eligible minute scans. Incomplete spans remain waiting; a completed
block is recorded once, including rejection. The fixed, predeclared catalog
contains single adverse-condition exclusions (opposed higher-timeframe bias,
unfavorable displayed depth, choppy/transition regimes, expansion/compression,
wide spreads and specified model-conditioned comparisons). No thresholds or
cross-products are optimized.

```powershell
.\.jewels-venv\Scripts\python.exe v3/improvement_research.py --config v3/automation.local.json --propose
.\.jewels-venv\Scripts\python.exe v3/improvement_research.py --config v3/automation.local.json --status
# Only with an eligible proposal, explicitly freeze a separate future campaign:
.\.jewels-venv\Scripts\python.exe v3/improvement_research.py --config v3/automation.local.json --start
```

Unknown conditions retain baseline. Each hypothesis must have at least 12
completed excluded observations across three days, negative excluded expectancy,
repeated negative days, adequate context and low unresolved fractions. The
existing paired opportunity, cost-stressed improvement, sample, drawdown and
stability gates also apply, including at least 30 completed retained signals
across three days. For model-conditioned hypotheses the known-condition fraction
is assessed within the applicable model, not diluted by other models. One passing
rule (if any) is chosen on stressed paired improvement with deterministic
tie-breaking. The proposal is not a statistical proof of a causal loss mechanism.

A manual start requires an eligible fresh proposal and a fresh quote. The
prospective validation lasts 14 days from that start, split into two fixed
seven-day folds. A boundary-crossing outcome is purged without replacing the
reserved opportunity. No interim re-selection, early pass, reused prospective
window or strategy promotion. Both folds independently need the same gates and
scan coverage. After completion, new development cannot overlap a previous
forward period. The pinned source checkpoints and configuration are verified
before collection; quote outcomes are bounded to the observed database prefix.

The existing watchdog advances a manually started campaign; alternatively use
`--watch` or `--update`. Reports: `improvement-proposal.json`,
`improvement-forward.json` and their respective history directories. The
read-only API `/improvement-research` and Signals dashboard show hypotheses,
retained/excluded performance and separate forward gates. Development evidence
is retrospective and may overlap other experiments; the two forward folds
test **this** frozen proposal only. These observations are quote-based, not
depth-fill simulations, realized trading returns or readiness certification.
No live or paper configuration, risk parameter, allocation, governance rule,
probability estimate, automatic promotion or order path is modified.

### XAUTUSD offline order-flow and feed reliability validation

`xautusd_flow_sensitivity.example.json` is an illustrative, prespecified
one-factor, 12-variant plan extending the existing parameter sensitivity
study. Copy it and match the native recording target, stop, selection cost and
explicit outcome cost before running. The baseline retains the 60s window,
20 trades, 20 size units, 60% absorption delta, 2 raw-tick absorption range,
one-tick footprint, 3:1 imbalance and minimum imbalance volume of 5.
Offline-only alternatives include 120/180s windows, 5/10-tick footprint
buckets (0.05/0.10 only if the verified exchange tick is 0.01), count and
volume thresholds, absorption delta/range and imbalance ratios. Optional
`footprint_min_volume` also supports a separately prespecified study.
Footprint buckets are anchored to integer exchange ticks and aggregate adjacent
price levels without changing actual market prices, traded volume, VWAP,
delta, raw price progress, auction profile, entry tick or execution settings.
Each variant recomputes evidence and only identical feature settings share
cached evidence; normal runtime snapshots still use native defaults.

Example, on a pinned recording backup after enough data exists:

```sh
python v3/parameter_sensitivity.py --db RECORDING_BACKUP.sqlite --symbol XAUTUSD --tick VERIFIED_TICK --plan REVIEWED_FLOW_PLAN.json --out NEW_FLOW_REPORT.json --start START_EPOCH --end END_EPOCH
```

The 12-variant plan uses the same audited, segmented, purged, chronological
development-selection and frozen holdout process as existing entry sensitivity.
Compare counts, complete/censored outcomes, net expectancy, mean favorable/
adverse excursions and completed-only drawdown. The dashboard's sensitivity
panel displays the actual evidence settings and completed drawdown for extended
studies. Counts are not a proven missed-trade rate or paired opportunity
comparison. Re-run a separately prespecified cost-stress study if required;
do not choose thresholds after examining the holdout. The analysis may be
insufficient if the baseline or any variant has too few complete observations.
No variant is automatically promoted. Replayed candidates under this revision
may differ from candidates persisted before this continuity change; record the
revision and do not treat mixed-version comparisons as prospective validation.

On an existing Ubuntu VM, stop the managed services, preserve the previous
config and recording journal, pull the reviewed branch, then edit only
`recording.historical_bootstrap` to `true` in the existing
`v3/automation.local.json`. Leave `paper`, tick, risk, account, paths and
other settings unchanged. Validate the actual exchange tick at startup. A
config edit changes the configuration identity: preserve earlier reports and
check any active prospective or paper campaign before restarting; do not
relabel old evidence as belonging to the changed config.

```sh
python v3/deployment.py stop --config v3/automation.local.json
git pull --ff-only origin jewels-v3-clean
# Back up the config and edit recording.historical_bootstrap as described.
python v3/deployment.py check --config v3/automation.local.json
python v3/deployment.py start --config v3/automation.local.json
python v3/deployment.py status --config v3/automation.local.json
```

Use the actual configured virtual environment's Python. Inspect the recording
log under the configured work directory for bootstrap success/fallback,
watchdog resets, repair outcomes and first-valid-book recovery times. In the
dashboard check recent contiguous candle counts and independent profile,
quote and evidence readiness; compare reset rate and scan/candidate rejection
rates on comparable periods. A feed reset must still censor crossing outcomes.
Hardware/network/exchange behavior and the real deployment need independent
confirmation; offline tests are not profitability or live readiness proof.

## Standalone XAUUSD OHLCV research branch

This offline module is deliberately separate from the XAUTUSD recorder,
runtime, SQLite event journal and supervised paper path. It performs **no
machine-learning training and no orders**. Use the actual historical data
provider's price increment and cost assumptions, not the Delta runtime tick
or synthetic order-flow messages.

### Input and causal multi-timeframe construction

The required authoritative file is 1-minute XAUUSD CSV with exact header:

```csv
timestamp,open,high,low,close,volume
2026-05-17T22:01:00.000Z,4528.97,4530.5199999999995,4525.51,4527.96,217
```

Explicitly confirm whether the timestamp is the candle **opening** or
**closing** time. UTC offsets are accepted; naive timestamps, duplicate or
unordered rows, off-minute times, nonfinite or invalid OHLCV values are
rejected. The importer reports missing intervals (which can be market
closures, not necessarily feed failures). No gaps are filled. The
1m source constructs complete 5m, 15m, and 1h UTC-aligned buckets and
resets structure windows at gaps. The optional separately supplied
`--csv-5m`, `--csv-15m`, `--csv-1h` files are cross-checked for
matching time, OHLC and volume; they do not override or enter the strategy.
`--higher-timestamp-convention` overrides the convention for those files
if needed. The report shows mismatches and missing coverage. Confirm the
provider and volume definition; volume is a relative activity proxy, not
aggressor volume. No CVD, footprint, order-book imbalance or traded VWAP
is inferred.

### Run locally (Windows PowerShell)

From the research branch, use the existing virtual environment (or standard
Python 3.10+); no new third-party package is required for this runner.
Replace paths and numeric examples with the reviewed **source-specific**
assumptions. Set the convention only after confirming the data provider.
The example cost, stop and tick are illustrations, not calibrated settings.

```powershell
git switch jewels-v3-ohlcv-backtest
$py = ".\.jewels-venv\Scripts\python.exe"
$common = @(
  "v3/historical_backtest.py",
  "--csv", "D:\Data\XAUUSD_1m.csv",
  "--csv-5m", "D:\Data\XAUUSD_5m.csv",
  "--csv-15m", "D:\Data\XAUUSD_15m.csv",
  "--csv-1h", "D:\Data\XAUUSD_1h.csv",
  "--timestamp-convention", "open",
  "--provider", "unknown",
  "--volume-kind", "unknown",
  "--tick", "0.01",
  "--cost-points", "0.20",
  "--stress-cost-points", "0.40",
  "--fixed-stop-points", "4",
  "--horizon-minutes", "60",
  "--min-complete", "30",
  "--out-dir", "historical-results-xauusd"
)
& $py @common --phase development
& $py @common --phase validation
# Only after the frozen validation report passes:
& $py @common --phase holdout
```

The default chronological split uses 50% / 25% / 25% of the observed
calendar-time span, not equal row counts or exact calendar months.
To prespecify calendar dates, add both `--validation-start` and
`--holdout-start` with explicit timezone-aware ISO timestamps. Reuse the
same arguments and output directory for all three phases. The source
hash, code revision, splits, costs, all policy settings and higher-file
audit are frozen in each report. A new report cannot overwrite an old
one. Development compares six predefined exit/filter policies; validation
and the final holdout test only the frozen selection and baseline.
An insufficient or failed validation keeps holdout sealed. This is a
single chronological development/validation/holdout campaign, not
automatically rolling retraining. The input audit can read all timestamps,
but signal/outcome evaluation is confined to the requested phase. The
last 60 minutes (or specified horizon) are purged rather than allowing
outcomes to cross a phase boundary.

The baseline uses a structural stop and nearest previously confirmed
untouched pool with minimum 2:1 net reference reward/risk. Other policies
use structural or fixed stops and a 2R gross target, 50% at 1R with a
next-candle-only break-even/prior-candle trailing stop toward 2R, strict
5m/15m/1h alignment, or a 1.25x relative volume confirmation. Fixed 2R
variants pay modeled cost and do not imply net 2R. Development reports
seven independent OHLC hypothesis streams (raid reversal, consolidation
raid reversal, continuation, zone flip, trend pullback, expansion, and
higher-timeframe raid/FVG); trend/expansion/raid-FVG are new OHLC proxies,
not exact replicas of live order-flow-gated models. The same predeclared
model priority and a single position per policy prevent overlapping
trades; independent model streams are not summed as portfolio results.

Reports contain chronological trade records, skip reasons, the first
100 overlap counterfactual examples (not proven missed trades), loss
examples, group metrics by model/regime/volatility/zone/UTC session/month,
cost-stress comparisons, win rate, profit factor, net expectancy,
completed-only drawdown and censored paths. Sessions are fixed UTC
buckets, not adjusted for daylight saving or official venue hours.
Candidates are formed only after candle close; entry uses the next
observed contiguous candle's open. Stops hit on an observed opening
gap use the worse open; target gaps use the target. A candle touching
stop and profit levels without known sequence takes the stop first.
Missing next opens skip; missing bars during positions censor. Costs are
modeled round trip once per completed position, not observed bid/ask,
funding or depth fills. MFE/MAE omit terminal candle ranges because
the extreme may occur after exit. Censored paths are not zero-P&L
trades. The partial trailing policy moves protection only after a
completed candle. This is not account-level performance or proof of
XAUTUSD transferability.

Run regression tests locally with:

```powershell
& $py -m unittest discover -s v3 -p "test_historical_backtest.py"
```

The real full-year results require the user's CSV files. The running
recording branch and its research reports remain unchanged.

### Follow-up historical diagnostics and refinement (failed campaign)

The initial OHLCV development and validation reports did not qualify any
policy. The standalone `historical_refinement.py` does **not** overwrite
the earlier reports, unlock the original failed campaign, train an ML
model, or change anything in the VM runtime. It requires the pair of
original failed reports and the *same* minute CSV bytes (the original
provider, convention, tick, cost, dates and phase boundaries are pinned).
The old source revision is checked with either LF or Windows CRLF
line endings. The new revision uses normalized line endings.

**Diagnose without CSV** — extract cost drag, risk-to-cost buckets,
adverse next-open drift, fully-held MFE buckets, observed stop exits
preceded by favorable excursions, repeat setup proxies, loss groups and
the bounded original overlap counterfactual examples:

```powershell
$py = ".\.jewels-venv\Scripts\python.exe"
& $py v3/historical_refinement.py --prior-dir historical-results-xauusd --out-dir historical-refinement-xauusd --phase diagnose
```

**Explore with the identical original 1m file** — use a new output
directory, same as the optional diagnose step:

```powershell
$refine = @(
  "v3/historical_refinement.py",
  "--prior-dir", "historical-results-xauusd",
  "--out-dir", "historical-refinement-xauusd",
  "--csv", "D:\Data\XAUUSD_1m.csv"
)
& $py @refine --phase explore
```

The fixed catalog contains 22 policies (original baseline, two controls
and 19 alternatives). It tests BPR and IFVG exclusion, breaker-only,
choppy/compression exclusion, 1.10/1.25/1.50 relative volume, one explicit
volume/zone combination, risk at least 5x/10x modeled cost, 1.5x wider
structural stops, repeat-setup deduplication, 15-minute same-side
cooldown, adverse next-open drift of at most 0.25R, delayed protection
and three-bar trailing, break-even-only protection, and 2x/3x holding
horizons. The original 2R and partial policies are controls; volume and
wider-stop alternatives use the 2R control family. Volume remains a
relative OHLCV activity proxy. No raw orders, synthetic book, or
exhaustive cross-product parameter search.

The original development span is split into two consecutive equal
calendar-time blocks; the already-inspected original validation span
forms the third exploratory block. These are **seen-data stability
checks**, not independent out-of-sample evidence. Each alternative
must have at least the original minimum completed count (at least 30),
low censoring, positive net points and mean net R at normal and stressed
costs, improve mean net R over the baseline at both cost levels, not
exceed the baseline stressed risk-normalized completed drawdown, and
have at least three positive UTC days in **every** block. The same common
maximum horizon purges all policies at each boundary. Because positions
are rescheduled independently within each fold, this baseline may differ
from the original aggregate baseline. The single winner, if any, is
chosen by worst-fold stressed mean R, with deterministic tie-breaking.
Stress is computed on the identical accepted fill path, not by selecting
another set of trades. It may be appropriate for no proposal to qualify.

**Validate only if explore.json selects an eligible candidate and the
original holdout has never been inspected**:

```powershell
& $py @refine --phase validate --confirm-unseen
```

The explicit flag attests the original holdout remains unseen; the
runner refuses an existing original holdout report, an absent or
ineligible exploration report, a mismatched source or frozen plan, and
existing output files. The two halves of the original holdout each
evaluate only the frozen candidate and baseline with the same gates.
No alternative is selected after either half. If either fails, do not
optimize and retest the same now-seen data; obtain a genuinely fresh
dataset. The new campaign uses the previously sealed holdout as its
final historical validation, not an additional untouched test set.
The reports are exclusive-create, hashed and checked by convention,
not cryptographically signed or protection against intentionally
changing files or running other experiments externally.

Outputs: `diagnose.json`, `explore.json`, `validate.json` in the
new directory. Exploration includes all fold metrics, stressed metrics,
gates and skips; validation contains the two frozen trade streams and
model/zone/regime/volatility/side groups. The original files are read
only. No actual full-data refinement result exists until the identical
CSV is replayed locally. XAUUSD OHLCV evidence cannot establish
XAUTUSD trading performance.

Run targeted tests:

```powershell
& $py -m unittest discover -s v3 -p "test_historical_refinement.py"
```

### Historical missed-opportunity audit (research only)

On the historical branch, use the same original one-minute CSV and the
original failed development/validation reports. The audit reconciles
every native decision with the saved original trades, then independently
replays **all** rejected candidates, not only the first 100 overlap
examples. Per reason it separates strict-policy counterfactuals from a
standardized structural-stop gross-2R reference, including cost stress,
unscorable paths and censored paths. Each rejected candidate is in the
ledger. Independent overlapping results are not additive P&L.

Windows PowerShell (replace the paths with your existing directories):

```powershell
$py = ".\.jewels-venv\Scripts\python.exe"
$csv = "D:\data\XAUUSD_1m.csv"
$prior = "historical-results-xauusd"
$out = "historical-missed-xauusd"
& $py v3/historical_missed_opportunities.py --phase audit --csv $csv --prior-dir $prior --out-dir $out
& $py v3/historical_missed_opportunities.py --phase explore --csv $csv --prior-dir $prior --out-dir $out
```

Exploration checks three fixed causal alternatives (range sweep/reclaim,
displaced range breakout, and aligned trend pullback/reclaim) missing a
same-side native signal on that candle. It compares a one-position
native gross-2R control against native plus one novel family over three
already-seen folds. No future price movement is used to generate a signal.
The original sealed holdout is not scanned, traded or used for selection.
The research requires positive normal and stressed results, improvement
over control, controlled drawdown, minimum completed samples and positive
novel results in every fold. No eligible candidate means stop.

Only if exploration selects a candidate, use a genuinely unseen,
nonoverlapping new 1m file from the same provider, instrument and timestamp
convention, starting at or after the **end** of the original CSV (not
the beginning of its holdout), with at least 14 calendar days:

```powershell
& $py v3/historical_missed_opportunities.py --phase validate --fresh-csv "D:\data\XAUUSD_fresh_1m.csv" --confirm-unseen --prior-dir $prior --out-dir $out
```

This validates only the frozen choice against the control on two fresh
folds. Do not rerun with other data to rescue a failed candidate. The
freshness attestation is the user's responsibility. Reports
`audit.json`, `explore.json` and `validate.json` are write-once.
All results are OHLCV reference research, not verified executable orders,
order-flow features, live probabilities, or permission to enable trading.

### Cost-aware research (after failed refinement and missed discovery)

This follow-up verifies the original, refinement and missed-opportunity
reports, without reusing the sealed original holdout. It is standalone
research, never a runtime or live-execution change. There are two matched
gross-2R controls (native and trend-pullback-only) and seven fixed
hypotheses. Cost-aware entries require structural risk of at least five
times stressed round-trip cost, a target of at least **net 2R at stressed
cost**, and a target distance no greater than the last 60 contiguous
closed minutes' high-low range. The latter is only a feasibility proxy,
not a predicted target or verified liquidity pool. Context variants test
5m/15m/1h alignment and avoid choppy/compressed/unknown environments;
one explicit exploratory variant also excludes 08–13 UTC. Protection
variants move the stop to cover stressed cost only after a fully held
bar closes at least 1R in favour, effective the next bar. Gaps may still
cause losses. No automatic parameter search or training is performed.

PowerShell (replace paths with your actual files):

```powershell
$py = ".\.jewels-venv\Scripts\python.exe"
$csv = "D:\data\XAUUSD_1m.csv"
$argsCommon = @("--prior-dir", "historical-results-xauusd",
    "--refinement-dir", "historical-refinement-xauusd",
    "--missed-dir", "historical-missed-xauusd",
    "--out-dir", "historical-cost-aware-xauusd")
& $py v3/historical_cost_aware.py --phase diagnose @argsCommon
& $py v3/historical_cost_aware.py --phase explore --csv $csv @argsCommon
```

`diagnose.json` needs no raw CSV and describes cost break-even, favourable
excursions and zone/regime/alignment/session groups. `explore.json` includes
full admitted trade ledgers, cost scenario metrics, skips and fold gates.
All three already-seen chronological folds must pass against the matched
control, including positive stressed points and expectancy, minimum
sample, censor and drawdown limits. Holdout bars are physically excluded
from replay. If no hypothesis qualifies, stop.

Only if a hypothesis qualifies, validate it once on genuinely unseen 1m
data starting at or after the original file's end, at least 14 calendar
days, same provider/instrument/convention, split into two fresh folds.
Never expose the reserved original holdout to this campaign:

```powershell
& $py v3/historical_cost_aware.py --phase validate --fresh-csv "D:\data\XAUUSD_fresh_1m.csv" --confirm-unseen @argsCommon
```

Reports are write-once and frozen validation rechecks the chosen
hypothesis, metrics, predecessor hashes and code revision. Results
are reference simulations, not exchange fills or order-flow evidence.

### Binance historical trade and depth research (separate branch)

Standalone public USD-M archive research for XAUUSDT and XAUTUSDT. It
does not connect to an account or affect Delta collection/execution.
Use the original ZIPs and published SHA-256 sidecars. The downloader
reports 404s separately from errors and never silently replaces corrupt
files. Raw trades are preferred when present; aggregated trades are a
separately identified reference source, not exact constituent ticks.

PowerShell from repository root:

```powershell
$py = ".\.jewels-venv\Scripts\python.exe"
& $py v3/binance_archive.py --root binance-data --symbol XAUUSDT --start 2026-12-24 --end 2026-12-27 --manifest binance-download.json
& $py v3/binance_replay.py --root binance-data --symbol XAUUSDT --start 2026-12-24 --end 2026-12-27 --tick .01 --cost-points .2 --stress-cost-points .4 --out binance-replay.json
```

Use explicit hypothetical costs and tick size appropriate to the research
instrument. The two cost values above are scenarios, not Binance fee quotes.
A replay requires all dates' trade (raw or aggregate), bookDepth and 1m
kline ZIPs; if a required archive is missing, select a smaller verified
range or acquire the missing archive. Replay at most 31 days per report.
The downloader also requests metrics, mark/index/premium candles and bookTicker;
these are retained for future research, not yet used in signals or fills.

Trade records reconcile with 1m OHLC, base volume, aggressive-buy volume
and, for raw prints, count. ID discontinuities are reported, never taken
alone as proof of missing trades. Reconciliation mismatches make
affected features unavailable and censor outcome paths. The strategy
uses closed candles only, a trailing 120-second footprint, UTC-day CVD
(null after an unreconciled minute), and the last historical depth
snapshot **strictly before** the trigger, age limited to 45 seconds.
Band depths are not price-level L2. Archive times are not receipt times.

Five prespecified policies compare native candle candidates with delta,
depth, joint confirmation, and stacked imbalance confirmation. A
hypothetical next trade print after 250ms latency is the reference entry;
the structural stop and gross 2R target are evaluated on observed prints,
with no timely entry skipped and stale/unreconciled paths censored.
Reports contain per-candidate features, reference outcomes, per-policy
admission decisions, rejection counterfactuals and normal/stress costs.
Independent counterfactuals overlap and are not additive profits.
Sessions reset daily in UTC; no overnight trades or cross-day warmup.
No bid/ask execution claim, funding model, ML training, independent
qualification or runtime settings promotion. Keep Delta and Binance
data isolated.
