import hashlib
import hmac
import unittest
from unittest.mock import patch

from broker_adapters.delta_exchange.client import DeltaAPIError, DeltaDemoClient, make_signature
from broker_adapters.delta_exchange.config import DeltaDemoConfig, TESTNET_REST_URL


class FakeResponse:
    def __init__(self, payload):
        import json
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


class DeltaAdapterTests(unittest.TestCase):
    def test_config_is_pinned_to_india_testnet(self):
        with self.assertRaises(ValueError):
            DeltaDemoConfig(base_url="https://api.india.delta.exchange")

    def test_config_requires_key_and_secret_together(self):
        with self.assertRaises(ValueError):
            DeltaDemoConfig(api_key="only-key")

    def test_signature_matches_delta_python_client_convention(self):
        secret, timestamp, path = "demo-secret", "1700000000", "/v2/positions"
        params = {"product_id": 7, "page_size": 20}
        prehash = "GET" + timestamp + path + "?product_id=7&page_size=20"
        expected = hmac.new(secret.encode(), prehash.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(make_signature(secret, "GET", timestamp, path, params), expected)

    def test_public_product_discovery_uses_testnet_and_get_only(self):
        seen = {}

        def opener(request, timeout):
            seen["url"] = request.full_url
            seen["method"] = request.get_method()
            seen["timeout"] = timeout
            return FakeResponse({"success": True, "result": [{"symbol": "BTCUSD"}]})

        client = DeltaDemoClient(DeltaDemoConfig(), opener=opener)
        self.assertEqual(client.list_products(), [{"symbol": "BTCUSD"}])
        self.assertEqual(seen["method"], "GET")
        self.assertTrue(seen["url"].startswith(TESTNET_REST_URL + "/v2/products?"))

    def test_account_endpoint_requires_credentials(self):
        with self.assertRaises(DeltaAPIError):
            DeltaDemoClient(DeltaDemoConfig()).get_positions()

    def test_only_v2_paths_are_allowed(self):
        client = DeltaDemoClient(DeltaDemoConfig())
        with self.assertRaises(ValueError):
            client._get("/v2/../orders")

    def test_demo_environment_is_required(self):
        with patch.dict("os.environ", {"DELTA_ENV": "production"}, clear=True):
            with self.assertRaises(ValueError):
                DeltaDemoConfig.from_env()


if __name__ == "__main__":
    unittest.main()
