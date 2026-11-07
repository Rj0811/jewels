"""
Unified Jewels HTTP Server & Quant Analysis API.
Serves the Jewels Web Dashboard and provides a high-performance REST API
backed directly by the Python ict_smc_system quant engine.
"""

import os
import sys
import json
import logging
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
                "engine": "Python ict_smc_system Core v1.0",
                "message": "Unified Quant Engine Connected"
            }
            self.wfile.write(json.dumps(resp).encode("utf-8"))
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
        if self.path == "/api/analyze":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                payload = json.loads(body) if body else {}

                candles = payload.get("candles", [])
                candles_by_tf = payload.get("candlesByTF", {})
                current_tf = payload.get("currentTF", "15m")

                # Run Python Quant Engine
                result = analyzer.run_full_analysis(candles, candles_by_tf, current_tf)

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
