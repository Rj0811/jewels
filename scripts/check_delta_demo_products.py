#!/usr/bin/env python3
"""Read-only discovery of products available on Delta Exchange India testnet."""
from __future__ import annotations

import json
import sys

from broker_adapters.delta_exchange import DeltaDemoClient, DeltaDemoConfig


def main() -> int:
    client = DeltaDemoClient(DeltaDemoConfig.from_env())
    try:
        products = client.list_products(states="live", page_size=100)
    except Exception as exc:
        print(f"Demo product discovery failed: {exc}", file=sys.stderr)
        return 2

    if isinstance(products, dict):
        rows = products.get("products", products.get("data", []))
    else:
        rows = products
    if not isinstance(rows, list):
        print("Unexpected product-list response; inspect raw API response.", file=sys.stderr)
        print(json.dumps(products, indent=2))
        return 3

    candidates = []
    for product in rows:
        haystack = " ".join(str(product.get(key, "")) for key in (
            "symbol", "description", "underlying_asset", "underlying_asset_symbol"
        )).lower()
        if any(token in haystack for token in ("xau", "gold", "bullion")):
            candidates.append(product)

    print(f"Live demo products returned: {len(rows)}")
    print("Gold/XAU candidates:")
    print(json.dumps(candidates, indent=2))
    if not candidates:
        print("No obvious gold/XAU product found. Do not substitute another instrument.")
    print("This utility is read-only; it does not access account credentials or place orders.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
