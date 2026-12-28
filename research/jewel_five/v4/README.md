# JEWEL FIVE V4 — statistical entry filter
November 2026 only, research, no live integration. V2 sweep/displacement/structure entry, +5/-5 points, 60m max, weekday UTC, one position, next minute open.
Run from repo root:
```bash
python -m pip install numpy pandas scikit-learn
python research/jewel_five/download.py --out binance-nov2026
for sub in '' /v2 /v3 /v4; do python -m unittest discover -s "research/jewel_five$sub" -p 'test_*.py'; done
python research/jewel_five/v4/run.py --data binance-nov2026 --out jewel-v4-results --tick-audit
```
A regularized multinomial logistic model (C=.2) predicts target, stop, and timeout. 14 causal features; median imputation and scaling fit only on training data. Expected net points = sum of outcome probabilities times training-only conditional gross payoff minus assumed two-sided costs (2 bps per side estimated from closed price). Labels are hypothetical and may overlap; evaluation executes at most one position.
Crossfit: train Nov 1–7 (153 labels), assess Nov 8–14 (135); fit final model Nov 1–14 (288 labels), assess Nov 15–21 (140). Threshold grid -1,-.5,-.25,0,.25,.5,1 expected net points. Require nonnegative threshold, >=20 executed trades and positive net mean in both development assessments. If none pass, report best adequate failed diagnostic. Lock model and threshold before generating Nov 22–30 candidate outcomes (138), already seen by V1–V3 and therefore not independent. Zero threshold separately reported as fixed comparator, never used to reselect.
Result: 0 eligible. Failed diagnostic threshold -1: 48 raw-replayed trades, gross -1.03, net -70.452, mean -1.4677 at 2 bps/side. Strict >=0 filter: 10 trades, gross +19.13, net +4.563, net-win 70%, 6/10 hit five-point target, PF 1.235. Earlier strict crossfit 18 trades, net -22.728; validation 6 trades, net +10.790. Insufficient sample and unstable. Holdout AUC .5021, Brier .2651 vs constant prior .2501 (lower is better). V2 is retained as baseline. 2,602 minutes / 3,654,089 raw trades fully replayed for selected/strict candidates; no missing minutes or entry mismatches. 16 tests across V1-V4 passed.
Model parameters JSON is auditable, not a production model artifact. No limit queue, latency, funding cash flows, market impact, or actual verified fee assumptions. No promotion. Do not keep tuning on this month; acquire an independently held-out dataset before evaluating again.
