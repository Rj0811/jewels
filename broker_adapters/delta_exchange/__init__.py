"""Read-only Delta Exchange India demo adapter."""

from .client import DeltaDemoClient, DeltaAPIError
from .config import DeltaDemoConfig

__all__ = ["DeltaDemoClient", "DeltaAPIError", "DeltaDemoConfig"]
