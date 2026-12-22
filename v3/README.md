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
