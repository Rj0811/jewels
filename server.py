"""
Unified Jewels HTTP Server & Quant Analysis API.
Serves the Jewels Web Dashboard and provides a high-performance REST API
backed directly by the Python ict_smc_system quant engine.
"""

import os
import sys
import json
import logging
import urllib.parse
import urllib.request
import urllib.error
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

# Ensure project root is in sys.path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from ict_smc_system.analyzer import QuantAnalyzer

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("JewelsServer")

# Initialize Python Quant Analyzer Singleton
analyzer = QuantAnalyzer()


class JewelsRequestHandler(SimpleHTTPRequestHandler):
    """
    HTTP Request Handler combining static web file serving
    and live quantitative pattern recognition API endpoints.
    """

    def __init__(self, *args, **kwargs):
        # Set directory to project root
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    def end_headers(self):
        # Add CORS and anti-caching headers for development
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        # Health check endpoint
        if self.path == "/api/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            resp = {
                "status": "ok",
                "engine": "Python ict_smc_system Core v3.0",
                "version": "v3",
                "symbol": "XAUUSD",
                "message": "Unified Quant Engine Connected"
            }
            self.wfile.write(json.dumps(resp).encode("utf-8"))
            return

        # Delta Exchange Proxy Endpoint to bypass browser CORS
        if self.path.startswith("/api/proxy"):
            try:
                parsed_url = urllib.parse.urlparse(self.path)
                params = urllib.parse.parse_qs(parsed_url.query)
                target_url = params.get("url", [None])[0]
                if not target_url:
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"status":"error","message":"Missing target url"}')
                    return

                req = urllib.request.Request(
                    target_url,
                    headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JewelsTrading/1.0",
                        "Accept": "application/json"
                    }
                )
                with urllib.request.urlopen(req, timeout=12) as response:
                    data = response.read()
                    self.send_response(response.status)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(data)
            except urllib.error.HTTPError as e:
                logger.error(f"Proxy HTTPError {e.code}: {e.reason}")
                err_data = e.read()
                self.send_response(e.code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(err_data if err_data else json.dumps({"status": "error", "message": str(e)}).encode("utf-8"))
            except Exception as e:
                logger.error(f"Proxy error: {e}")
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(e)}).encode("utf-8"))
            return

        # Redirect root to jewels dashboard
        if self.path in ("/", ""):
            self.send_response(302)
            self.send_header("Location", "/jewels/index.html")
            self.end_headers()
            return

        # Fallback to standard static file server
        super().do_GET()

    def do_POST(self):
        if self.path == "/api/scalp-analysis":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                if content_length <= 0 or content_length > 2_000_000:
                    self.send_response(413)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"status":"error","message":"Invalid scalp analysis payload size."}')
                    return
                body = self.rfile.read(content_length).decode("utf-8")
                payload = json.loads(body) if body else {}
                from ict_smc_system.scalp import analyze_xauusd_hybrid
                result = analyze_xauusd_hybrid(
                    payload.get("candlesByTF", {}),
                    symbol=payload.get("symbol", ""),
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(result).encode("utf-8"))
            except ValueError as e:
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(e)}).encode("utf-8"))
            except Exception as e:
                logger.error(f"Scalp analysis error: {e}", exc_info=True)
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(e)}).encode("utf-8"))
            return

        if self.path == "/api/analyze":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                payload = json.loads(body) if body else {}

                symbol = str(payload.get("symbol", "")).upper()
                if symbol != "XAUUSD":
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"status": "error", "message": "Jewels v3 analyses XAUUSD only."}).encode("utf-8"))
                    return

                candles = payload.get("candles", [])
                candles_by_tf = payload.get("candlesByTF", {})
                current_tf = payload.get("currentTF", "15m")

                # Run Python Quant Engine
                result = analyzer.run_full_analysis(candles, candles_by_tf, current_tf)
                result["symbol"] = "XAUUSD"
                result["version"] = "v3"

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(result).encode("utf-8"))

            except Exception as e:
                logger.error(f"Analysis error: {e}", exc_info=True)
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                err_resp = {"status": "error", "message": str(e)}
                self.wfile.write(json.dumps(err_resp).encode("utf-8"))
            return

        # Unknown POST endpoint
        self.send_response(404)
        self.end_headers()


def run_server(port: int = 3000):
    server_address = ("", port)
    httpd = ThreadingHTTPServer(server_address, JewelsRequestHandler)
    logger.info(f"JEWELS Unified Quant Server running at http://localhost:{port}/jewels/index.html")
    logger.info(f"API Endpoint active at http://localhost:{port}/api/analyze")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down server...")
        httpd.server_close()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 3000
    run_server(port)

