# Phase 2.6 rule inventory

Research classification only; no threshold changes authorized by this inventory.
Essential = strategy identity or chronology/geometry. Contextual = candidate for controlled ablation. Review = unresolved implementation or execution concern.

| Module | Current rule | Classification |
|---|---|---|
| strategy.py | Displaced CHoCH reversal / BOS continuation | Essential event type; displacement threshold contextual |
| strategy.py | Macro alignment, premium/discount, killzone | Contextual |
| strategy.py | POI expiry 15 bars, ATR stop cap | Contextual |
| strategy.py | Nearest target, synthetic fallback, RR floor | Review target realism; RR contextual |
| pro_trader_brain.py | Unbroken level, direction, tap/reclaim | Essential |
| pro_trader_brain.py | Fresh or first touch, 15m+ level | Contextual |
| pro_trader_brain.py | Same candle rejection, 0.25 ATR zone padding, six-bar stop | Contextual |
| pro_trader_brain.py | Structural target 1.8–3.5R | Contextual; preserve geometry |
| pro_trader_brain.py | Base score 80, +5 confluences | Review uncalibrated score |
| continuation_engine.py | Directional BOS, no opposite invalidation, pullback | Essential |
| continuation_engine.py | BOS age 20 bars, same candle rejection, 2R minimum | Contextual |
| continuation_engine.py | 1.2 ATR midpoint entry, 0.5R opposing POI | Review execution / contextual |
| scalping_engine.py | Sweep before MSS, FVG retest | Essential |
| scalping_engine.py | 5m/3m alignment, MSS age 8 bars, body ratio 0.5 | Contextual |
| scalping_engine.py | 1.2 ATR midpoint entry, 0.5R opposing POI, 2R floor | Review execution / contextual |
| analyzer.py | Four confluences, PD 52/48 thresholds, 15m CHoCH within 4 bars | Contextual |
| analyzer.py | Synthetic 2.5R target | Review |
| analyzer.py | Scorer trained from saved six-month CSV during initialization | Review potential research leakage; do not use for out-of-sample selection |
| replay | Completed candle availability, future rejection, duplicate prevention | Essential |
| replay | 600-bar rolling history, two-day evaluation | Research settings |
| regime_engine.py | DataDrivenTradeScorer is fitted classifier, not validated regime router | Review |

## Experiment protocol
Preserve strict baseline; isolate one contextual rule at a time on identical windows and execution assumptions. Record candidate counts, rejection reasons, realized R, costs and sample size. No optimization on holdout. OTE/PO3 currently confluence subset, not independent strategy. Full pattern detector and execution audit remain pending.
