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
