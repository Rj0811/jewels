"""Read-only REST client for Delta Exchange India demo/testnet.

No POST, PUT, PATCH, or DELETE support is intentionally implemented.
Strategy code must never receive broker credentials.
"""
from __future__ import annotations
import hashlib
import hmac
import json
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus
from urllib.request import Request, urlopen

from .config import DeltaDemoConfig, TESTNET_REST_URL


class DeltaAPIError(RuntimeError):
    """Raised for transport errors or unsuccessful Delta API responses."""


def _query_string(params: dict[str, Any] | None) -> str:
    if not params:
        return ""
    return "?" + "&".join(
        f"{key}={quote_plus(str(value))}" for key, value in params.items() if value is not None
    )


def make_signature(secret: str, method: str, timestamp: str, path: str,
                   params: dict[str, Any] | None = None, body: str = "") -> str:
    # Delta's published Python client includes the leading '?' in the signed query string.
    prehash = method.upper() + timestamp + path + _query_string(params) + body
    return hmac.new(secret.encode("utf-8"), prehash.encode("utf-8"), hashlib.sha256).hexdigest()


class DeltaDemoClient:
    """Read-only client pinned to Delta Exchange India's demo/testnet."""

    def __init__(self, config: DeltaDemoConfig, opener: Callable[..., Any] = urlopen):
        if config.base_url.rstrip("/") != TESTNET_REST_URL:
            raise ValueError("Refusing non-testnet Delta endpoint")
        self.config = config
        self._opener = opener

    def _headers(self, path: str, params: dict[str, Any] | None,
                 authenticated: bool) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": self.config.user_agent,
        }
        if authenticated:
            if not self.config.api_key or not self.config.api_secret:
                raise DeltaAPIError("Read-only demo API credentials are required for this endpoint")
            timestamp = str(int(time.time()))
            headers.update({
                "api-key": self.config.api_key,
                "timestamp": timestamp,
                "signature": make_signature(
                    self.config.api_secret, "GET", timestamp, path, params=params
                ),
            })
        return headers

    def _get(self, path: str, params: dict[str, Any] | None = None,
             authenticated: bool = False) -> Any:
        if not path.startswith("/v2/") or ".." in path:
            raise ValueError("Only explicit Delta v2 API paths are allowed")
        query = _query_string(params)
        request = Request(
            self.config.base_url.rstrip("/") + path + query,
            headers=self._headers(path, params, authenticated),
            method="GET",
        )
        try:
            with self._opener(request, timeout=self.config.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise DeltaAPIError(f"Delta HTTP {exc.code}: {detail}") from exc
        except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise DeltaAPIError(f"Delta request failed: {exc}") from exc

        if isinstance(payload, dict) and payload.get("success") is False:
            raise DeltaAPIError(f"Delta API rejected request: {payload.get('error', payload)}")
        if isinstance(payload, dict) and "result" in payload:
            return payload["result"]
        return payload

    def list_products(self, states: str = "live", page_size: int = 100) -> Any:
        """Discover available contracts; never assume XAUUSD exists on Delta."""
        if not 1 <= page_size <= 100:
            raise ValueError("page_size must be between 1 and 100")
        return self._get("/v2/products", {"states": states, "page_size": page_size})

    def get_ticker(self, symbol: str) -> Any:
        if not symbol or "/" in symbol:
            raise ValueError("A Delta product symbol is required")
        return self._get(f"/v2/tickers/{symbol}")

    def get_candles(self, symbol: str, resolution: str,
                    start_epoch: int, end_epoch: int) -> Any:
        if not symbol or "/" in symbol:
            raise ValueError("A Delta product symbol is required")
        if end_epoch <= start_epoch:
            raise ValueError("end_epoch must be greater than start_epoch")
        allowed = {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d", "1w"}
        if resolution not in allowed:
            raise ValueError(f"Unsupported candle resolution: {resolution}")
        return self._get("/v2/history/candles", {
            "resolution": resolution, "symbol": symbol,
            "start": start_epoch, "end": end_epoch,
        })

    def get_positions(self, product_id: int | None = None) -> Any:
        params = {"product_id": product_id} if product_id is not None else None
        return self._get("/v2/positions", params, authenticated=True)

    def get_wallet_balances(self) -> Any:
        return self._get("/v2/wallet/balances", authenticated=True)
