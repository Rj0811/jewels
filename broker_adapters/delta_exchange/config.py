"""Fail-closed configuration for the Delta Exchange India demo environment."""
from __future__ import annotations
import os
from dataclasses import dataclass

TESTNET_REST_URL = "https://cdn-ind.testnet.deltaex.org"

@dataclass(frozen=True)
class DeltaDemoConfig:
    """Demo-only, read-only access. Production hosts are refused."""
    api_key: str | None = None
    api_secret: str | None = None
    base_url: str = TESTNET_REST_URL
    timeout_seconds: float = 8.0
    user_agent: str = "jewels-xauusd-research/0.1"

    def __post_init__(self) -> None:
        if self.base_url.rstrip("/") != TESTNET_REST_URL:
            raise ValueError("Only the Delta Exchange India demo/testnet REST URL is permitted")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if bool(self.api_key) != bool(self.api_secret):
            raise ValueError("DELTA_DEMO_API_KEY and DELTA_DEMO_API_SECRET must be supplied together")

    @classmethod
    def from_env(cls) -> "DeltaDemoConfig":
        if os.getenv("DELTA_ENV", "demo").strip().lower() != "demo":
            raise ValueError("This adapter is demo-only: set DELTA_ENV=demo")
        requested_url = os.getenv("DELTA_BASE_URL", TESTNET_REST_URL).rstrip("/")
        if requested_url != TESTNET_REST_URL:
            raise ValueError("DELTA_BASE_URL cannot point to production or another host")
        return cls(
            api_key=os.getenv("DELTA_DEMO_API_KEY") or None,
            api_secret=os.getenv("DELTA_DEMO_API_SECRET") or None,
        )
