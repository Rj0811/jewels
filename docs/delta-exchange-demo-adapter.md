# Delta Exchange India demo adapter — implementation plan

## Status

Phase 0 scaffold only. The adapter is pinned to Delta Exchange India's demo/testnet REST host and exposes read-only GET operations. It has no order placement, amendment, cancellation, leverage, or position-closing methods. No credentials are stored in this repository and no trades have been sent.

## Environment and authentication

Use the India demo/testnet environment:

- REST: https://cdn-ind.testnet.deltaex.org
- Public WebSocket: wss://socket-ind-pub.testnet.deltaex.org
- Private WebSocket: wss://socket-ind.testnet.deltaex.org

Delta documents that demo API keys must be used with the India testnet host. India production keys and hosts are separate. This adapter refuses any REST base URL other than the demo host.

Create a demo API key with read-only permissions only. Do not enable trading permission. Keep credentials outside GitHub and the repository:

- DELTA_ENV=demo
- DELTA_DEMO_API_KEY=<demo read-only key>
- DELTA_DEMO_API_SECRET=<demo read-only secret>

Never paste credentials into chat, source files, GitHub issues, Actions logs, or commit history.

## Important instrument check: XAUUSD availability

Do not assume Delta Exchange India lists a gold contract matching the XAUUSD instrument in the existing research data. At startup, call GET /v2/products?states=live and inspect returned symbols, underlying assets, contract type, quote currency, contract value, tick size, trading status and settlement currency.

If there is no live/demo gold instrument with compatible price units and contract economics, stop the broker integration for XAUUSD. Do not silently substitute a crypto product, index, or unrelated gold proxy. The existing XAUUSD research feed and Delta's tradable product must be proven comparable before execution work proceeds.

## Adapter contract

Implemented read-only methods:

- list_products() — discover live demo products.
- get_ticker(symbol) — fetch a product ticker.
- get_candles(symbol, resolution, start_epoch, end_epoch) — retrieve OHLC history.
- get_positions(product_id=None) — authenticated read-only account query.
- get_wallet_balances() — authenticated read-only account query.

The REST signer follows Delta's published Python client convention: HMAC-SHA256 over method + timestamp + path + query string (including the leading ?) + body. Authenticated requests require an accurate system clock; Delta documents a five-second signature freshness window and requires a User-Agent header.

## Phased implementation

### Phase 0 — safe adapter scaffold (current)
- Pin the host to India demo/testnet.
- Implement GET-only REST transport and request signing.
- Add tests for environment pinning, signature construction, credential pairing and GET-only usage.
- Do not place, modify or cancel orders.

### Phase 1 — instrument and feed verification
- Discover demo products and confirm whether a compatible gold contract exists.
- Verify quote fields, timestamp units, candle timestamps, resolution support, tick size, lot size, contract multiplier and trading status.
- Add public WebSocket ticker/order-book/candlestick ingestion only after validating the testnet channel protocol.
- Persist raw bid/ask and event timestamps for spread and execution-quality research.

### Phase 2 — account-state reconciliation (read-only)
- Connect with a read-only demo key.
- Compare REST positions, wallet balances and open orders with WebSocket account events.
- Handle disconnects, stale data, duplicate events and sequence gaps.
- No order-entry permission.

### Phase 3 — paper execution simulator
- Simulate order lifecycle, partial fills, rejection, latency, spread, fees and slippage.
- Compare simulator fills with observed demo market data.
- Keep the model unable to access broker credentials.

### Phase 4 — approval workflow and risk controller
- Define human approval for uncertain or novel contexts.
- Define maximum per-trade risk, daily loss, exposure, stale-feed and kill-switch policies.
- Add idempotent client order IDs and reconciliation before any order-entry capability is considered.

### Phase 5 — demo-only execution review
- Only after the previous phases pass independent tests, consider adding an isolated demo order executor.
- It must require explicit configuration and approval, remain blocked from production endpoints, and never share credentials with the model process.
- Live trading is out of scope for this branch and requires a separate explicit decision.

## Run the local tests

From the repository root:

```bash
python -m unittest tests/test_delta_exchange_adapter.py -v
```

No API credentials or network access are needed for these tests.
