# Jewels Pro paper-trade cost model

Paper trades are journal simulations only. They do not submit orders to Delta Exchange.

## Position sizing

The journal uses an explicit USD notional assumption, not an inferred XAUT contract lot size:

- `JEWELS_PAPER_NOTIONAL_USD` (default: `1000`)
- Paper quantity is calculated as notional divided by the signal entry price.

This is a sizing convention for comparing trades. It is not a claim about Delta's minimum order size, lot size, or contract multiplier. Confirm XAUTUSD contract specifications before using the journal to estimate an actual account result.

## Trading fees

The logger estimates an entry fee and each exit fee on the corresponding notional, including GST:

- `JEWELS_TAKER_FEE_RATE` (default: `0.0001`, or 0.01% for XAUTUSD)
- `JEWELS_MAKER_FEE_RATE` (default: `0.0001`, or 0.01% for XAUTUSD; reserved for a future explicit maker-fill mode)
- `JEWELS_FEE_GST_RATE` (default: `0.18`, or 18%)

The defaults now use Delta Exchange India's published XAUTUSD product fee of 0.01% maker / 0.01% taker, plus 18% GST on trading fees. These values are product-specific published rates, but account-specific promotions or fee changes may apply; override the environment values if needed.

TP1 fees are calculated on the 50% scale-out; the final exit fee is calculated on the remaining quantity. Reported `netPnlUsd` and `netPnlR` are after these estimated trading fees, but before funding.

## Funding

Funding is recorded only from normalized, verified settlement events supplied to `/api/analyze` as `fundingEvents`. Each event must include a stable `eventId`, settlement `time` (Unix seconds or milliseconds), decimal `rate`, and settlement `markPrice`; `symbol` defaults to the request symbol. Positive rates are treated as longs paying and shorts receiving. A trade is charged only if it was open at the snapshot (`openedAt <= time < closedAt`), and each event is applied once per trade. The notional calculation is paper quantity × settlement mark price × rate. This is a normalized event-ledger interface, not an automatic Delta feed: the dashboard does not yet fetch/verify the XAUTUSD funding stream, so absent events remain unmodeled and dashboard totals exclude unobserved funding.

## Timestamp convention

Delta candle timestamps are normalized to Unix seconds by the dashboard and represent candle start times. The signal's candle is excluded from post-entry OHLC outcome checks; only candles with a timestamp strictly later than the stored signal/open timestamp can trigger TP/SL. This is intentionally conservative because the signal is produced from the latest candle and its earlier OHLC range must not be replayed as post-entry movement.

## Interpretation

- `grossPnlR`: gross strategy result including the 50% TP1 scale-out.
- `feesUsd`: estimated entry and exit trading fees including GST.
- `netPnlUsd`, `netPnlR`: gross result less estimated trading fees plus recorded funding events.
- Unobserved funding remains excluded; this is not an exchange-reconciled net result.
