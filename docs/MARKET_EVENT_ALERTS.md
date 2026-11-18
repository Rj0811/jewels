# JEWELS Market Event and Trade Verification Alerts

## Current behavior
- Uses the existing Delta candle pipeline in the dashboard; no second exchange adapter.
- Scans completed 1m candles for a wick beyond the prior 20-bar high/low followed by a close back inside.
- Adds 5m structure and 1h directional context where data is available.
- A trade is labelled SETUP_FORMING only when 1m displacement and a 1m close-confirmed structure break are both present.
- Even then, entry_confirmed is always false: a post-shift FVG retest/rejection is still required.
- Sends separate Telegram event and verification messages. Duplicate alerts are suppressed in server memory.
- Optional OpenAI Responses API commentary is enabled only when OPENAI_API_KEY is set. It cannot promote a setup to entry-ready.
- No order placement, no paper execution, and no automatic execution.

## Server environment
Configure these variables in the hosting provider's server-side environment (never in browser JavaScript or Git):
- JEWELS_TELEGRAM_BOT_TOKEN
- JEWELS_TELEGRAM_CHAT_ID
- OPENAI_API_KEY (optional)
- JEWELS_AI_MODEL (optional; defaults to gpt-4.1-mini)

Restart/redeploy the Python server after setting variables. Use a private Telegram bot and send it /start before testing. Do not commit credentials or paste them into chat.

## Runtime prerequisites and limitations
- The Python server must be running and reachable at /api/market-events.
- The dashboard only submits alerts when it has real Delta candles for 1m, 5m, 15m and 1h. Synthetic/demo fallback candles are not sent to the alert endpoint.
- The initial scanner runs when the dashboard analysis refresh runs; it is not an independent 24/7 daemon. The browser/dashboard must remain active and refreshes must continue.
- De-duplication is in-memory and resets on server restart. A persistent event store and independent background worker are future hardening tasks.
- Historical bid/ask, spread, commission and slippage are not modelled. Alerts are not proof of profitable trades.
- The current v1 liquidity detector is a rolling 20-bar range sweep heuristic, not a complete institutional-liquidity classifier. The verifier intentionally returns WAIT unless displacement and structure break align; it never calls a trade confirmed.

## API
POST /api/market-events
JSON body: { "symbol": "XAUTUSD", "dataSource": "delta_live", "candlesByTF": { "1m": [], "5m": [], "15m": [], "1h": [] } }

Requests tagged as demo/fallback data are rejected. The endpoint only analyses XAUTUSD/XAUUSD.
