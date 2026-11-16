# XAUUSD paper trading (local simulation only)

This branch adds an isolated paper ledger. It does not authenticate to Delta Exchange,
connect to private broker endpoints, submit orders, or modify the live execution path.

## Strategy under observation

- 1h EMA20/EMA50 regime as directional context.
- Completed 5m 10-bar liquidity sweep.
- 1m displacement, structure break and three-candle FVG.
- First qualifying FVG retest/rejection; simulated entry at the next 1m open.
- Stop beyond the sweep extreme by max(0.15 x ATR(5m), 0.25 price points).
- Fixed 5-point target; 240-minute time stop.
- OHLC ambiguity is resolved conservatively: stop is assumed first if stop and target
  are both touched in one 1m candle.
- 0.63 points is deducted as an illustrative spread assumption, not a measured live
  or historical spread. Commission, funding/swap, slippage and latency are not modelled.

The previously researched logistic-regression filter is deliberately **not enabled**:
its untouched out-of-sample expectancy remained negative after the assumed spread.
This paper strategy is a deterministic research candidate, not a validated edge.

## Run

Start the existing server with `python server.py`. The ledger is stored locally at
`data/paper_trading/xauusd_trades.json` by default. Override the location with
`JEWELS_PAPER_LEDGER=/path/to/file.json`. The local ledger is git-ignored.

The dashboard's analysis endpoint is unchanged. To explicitly update the paper ledger,
POST completed candles to `/api/paper-trading`:

```json
{
  "paper_only": true,
  "symbol": "XAUUSD",
  "currentTF": "1m",
  "candles": [],
  "candlesByTF": {
    "5m": [],
    "15m": [],
    "1h": []
  }
}
```

The arrays must contain real feed OHLC bars, sorted oldest to newest, with Unix-second
`time` values. Do not send generated demo/fallback candles. The 1m array is supplied
as `candles`; higher timeframe arrays go in `candlesByTF`. Use only completed bars
for all timeframes. The API rejects missing timeframe data and symbols other than
XAUUSD.

- `GET /api/paper-trading` returns the current ledger and summary.
- `GET /api/paper-trading.csv` exports the trade history.
- The ledger starts forward-only from the first observed completed 1m bar; it does not
  backfill simulated trades from the chart's historical candles. It retains open and
  closed hypothetical trades, entries, stops, targets, exits, assumed costs, and net points/R.

The service is intentionally opt-in and is not yet auto-triggered by the dashboard.
No broker orders are possible through these endpoints. A paper record is not proof
of a fill or a guarantee that a real broker could execute at the simulated price.

## Validation

Run `python -m unittest discover -s tests -v`. The tests cover ledger idempotency,
target closure and missing-data handling. Further work is required for full historical
walk-forward replay, bid/ask spread capture, fees, and paper-trading UI integration.
