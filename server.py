"""
Unified Jewels HTTP Server & Quant Analysis API.
Serves the Jewels Web Dashboard and provides a high-performance REST API
backed directly by the Python ict_smc_system quant engine.
"""

import csv
import io
import os
import sys
import json
import logging
import urllib.parse
import urllib.request
import urllib.error
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from ict_smc_system.analyzer import QuantAnalyzer
from ict_smc_system.paper_trading import PaperTradingLedger

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("JewelsServer")

analyzer = QuantAnalyzer()
paper_ledger = PaperTradingLedger()


class JewelsRequestHandler(SimpleHTTPRequestHandler):
    """Static dashboard, analysis API, and explicitly opt-in paper ledger."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    def _send_json(self, status_code, payload):
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_error(405, "Cross-origin requests are not supported")

    def do_GET(self):
        if self.path == "/api/health":
            return self._send_json(200, {
                "status": "ok",
                "engine": "Python ict_smc_system Core v1.0",
                "paper_trading": "local_simulation_only",
                "broker_orders_enabled": False,
                "message": "Unified Quant Engine Connected"
            })

        if self.path == "/api/paper-trading":
            try:
                return self._send_json(200, paper_ledger.summary())
            except Exception as exc:
                logger.error("Paper ledger read failed: %s", exc, exc_info=True)
                return self._send_json(500, {"status": "error", "message": str(exc)})

        if self.path == "/api/paper-trading.csv":
            try:
                ledger = paper_ledger._read()
                output = io.StringIO()
                fields = [
                    "trade_id", "symbol", "direction", "status", "entry_time",
                    "entry", "stop", "target", "exit_time", "exit_price",
                    "exit_reason", "gross_points", "spread_assumption_points",
                    "net_points", "r_multiple_net", "bias_15m", "counter_15m"
                ]
                writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(ledger["trades"])
                body = output.getvalue().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="xauusd-paper-trades.csv"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                logger.error("Paper ledger export failed: %s", exc, exc_info=True)
                return self._send_json(500, {"status": "error", "message": str(exc)})
            return

        if self.path.startswith("/api/proxy"):
            try:
                parsed_url = urllib.parse.urlparse(self.path)
                params = urllib.parse.parse_qs(parsed_url.query)
                target_url = params.get("url", [None])[0]
                if not target_url:
                    return self._send_json(400, {"status": "error", "message": "Missing target url"})
                target = urllib.parse.urlparse(target_url)
                allowed_hosts = {"api.india.delta.exchange", "api.delta.exchange", "cdn-ind.testnet.deltaex.org"}
                if (target.scheme != "https" or target.hostname not in allowed_hosts
                        or target.port not in (None, 443) or target.username or target.password
                        or not target.path.startswith("/v2/") or target.query == ""):
                    return self._send_json(403, {"status": "error", "message": "Proxy target is not an approved Delta public API URL"})
                req = urllib.request.Request(
                    target_url,
                    headers={"User-Agent": "JewelsPaperResearch/1.0", "Accept": "application/json"},
                    method="GET"
                )
                class NoRedirect(urllib.request.HTTPRedirectHandler):
                    def redirect_request(self, req, fp, code, msg, headers, newurl):
                        return None
                opener = urllib.request.build_opener(NoRedirect)
                with opener.open(req, timeout=12) as response:
                    data = response.read(8 * 1024 * 1024 + 1)
                    if len(data) > 8 * 1024 * 1024:
                        return self._send_json(502, {"status": "error", "message": "Upstream response too large"})
                    self.send_response(response.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
            except urllib.error.HTTPError as exc:
                logger.error("Proxy HTTPError %s: %s", exc.code, exc.reason)
                err_data = exc.read()
                self.send_response(exc.code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(err_data or json.dumps({"status": "error", "message": str(exc)}).encode("utf-8"))
            except Exception as exc:
                logger.error("Proxy error: %s", exc)
                return self._send_json(502, {"status": "error", "message": str(exc)})
            return

        if self.path in ("/", ""):
            self.send_response(302)
            self.send_header("Location", "/jewels/index.html")
            self.end_headers()
            return
        super().do_GET()

    def do_POST(self):
        if self.path == "/api/analyze":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                if content_length < 0 or content_length > 8 * 1024 * 1024:
                    return self._send_json(413, {"status": "error", "message": "Request body too large"})
                payload = json.loads(self.rfile.read(content_length).decode("utf-8")) if content_length else {}
                result = analyzer.run_full_analysis(
                    payload.get("candles", []),
                    payload.get("candlesByTF", {}),
                    payload.get("currentTF", "15m")
                )
                return self._send_json(200, result)
            except Exception as exc:
                logger.error("Analysis error: %s", exc, exc_info=True)
                return self._send_json(500, {"status": "error", "message": str(exc)})

        if self.path == "/api/paper-trading":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                if content_length < 0 or content_length > 8 * 1024 * 1024:
                    return self._send_json(413, {"status": "error", "message": "Request body too large"})
                payload = json.loads(self.rfile.read(content_length).decode("utf-8")) if content_length else {}
                if payload.get("paper_only") is not True:
                    return self._send_json(400, {
                        "status": "error",
                        "message": "Set paper_only=true to confirm this is a simulation request."
                    })
                symbol = str(payload.get("symbol", "")).upper()
                if symbol != "XAUUSD":
                    return self._send_json(400, {
                        "status": "error",
                        "message": "Paper strategy is restricted to the XAUUSD symbol."
                    })
                bars = dict(payload.get("candlesByTF") or {})
                current_tf = str(payload.get("currentTF", "1m")).lower()
                if current_tf == "1m" and payload.get("candles"):
                    bars["1m"] = payload["candles"]
                if not all(bars.get(tf) for tf in ("1m", "5m", "15m", "1h")):
                    return self._send_json(400, {
                        "status": "error",
                        "message": "Supply completed 1m, 5m, 15m and 1h candles. No synthetic/fallback bars should be sent."
                    })
                summary = paper_ledger.update(symbol, bars)
                return self._send_json(200, summary)
            except Exception as exc:
                logger.error("Paper trading update failed: %s", exc, exc_info=True)
                return self._send_json(500, {"status": "error", "message": str(exc)})
            return

        self.send_error(404)


def run_server(host: str = "127.0.0.1", port: int = 3000):
    # Loopback-only by default. Use a private reverse proxy such as Tailscale Serve.
    server_address = (host, port)
    httpd = ThreadingHTTPServer(server_address, JewelsRequestHandler)
    httpd.daemon_threads = True
    logger.info("JEWELS server bound to %s:%s", host, port)
    logger.info("Dashboard: http://%s:%s/jewels/index.html", host, port)
    logger.info("Analysis API: http://localhost:%s/api/analyze", port)
    logger.info("Paper ledger: http://localhost:%s/api/paper-trading", port)
    logger.info("Paper trading only; broker order routing is not implemented.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down server...")
        httpd.server_close()


if __name__ == "__main__":
    host = os.environ.get("JEWELS_HOST", "127.0.0.1")
    port = int(os.environ.get("JEWELS_PORT", sys.argv[1] if len(sys.argv) > 1 else "3000"))
    run_server(host, port)
