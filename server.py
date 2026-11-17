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
from ict_smc_system.trade_logger import TradeLogger

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("JewelsServer")

# Initialize Python Quant Analyzer & Persistent Trade Logger Singletons
analyzer = QuantAnalyzer()
trade_logger = TradeLogger(os.path.join(BASE_DIR, "logs", "trades.json"))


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
        # Redirect root to Jewels dashboard
        if self.path in ("/", ""):
            self.send_response(302)
            self.send_header("Location", "/jewels/index.html")
            self.end_headers()
            return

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

        # Trade Log API
        if self.path == "/api/trades":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            resp = {"status": "ok", **trade_logger.get_summary()}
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
        if self.path == "/api/trades/clear":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            resp = {"status": "ok", **trade_logger.clear()}
            self.wfile.write(json.dumps(resp).encode("utf-8"))
            return

        if self.path == "/api/analyze":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                payload = json.loads(body) if body else {}

                symbol = payload.get("symbol", "PAXGUSD")
                candles = payload.get("candles", [])
                candles_by_tf = payload.get("candlesByTF", {})
                current_tf = payload.get("currentTF", "15m")

                # Run Python Quant Engine
                result = analyzer.run_full_analysis(candles, candles_by_tf, current_tf)

                # Update open trade outcomes & log new TRIGGERED setups
                kz_session = result.get("ict", {}).get("killZones", {}).get("currentSession", "Off-Session")
                trade_log = trade_logger.process_analysis(
                    symbol=symbol,
                    current_tf=current_tf,
                    current_price=result.get("currentPrice", 0.0),
                    candles=candles,
                    execution_plan=result.get("executionPlan"),
                    kill_zone=kz_session,
                )
                active_trade = trade_log.get("activeTrade")
                if active_trade:
                    result["executionPlan"] = {
                        "setupType": active_trade["direction"],
                        "status": f"TRIGGERED (Locked {active_trade['id']})",
                        "htfZone": active_trade["htfZone"],
                        "ltfTrigger": active_trade["ltfTrigger"],
                        "tf": active_trade["timeframe"],
                        "entryPrice": active_trade["entryPrice"],
                        "stopLoss": active_trade["stopLoss"],
                        "takeProfit": active_trade["takeProfit"],
                        "riskReward": f"{active_trade['riskReward']:.2f} R",
                        "triggerTime": active_trade["triggerTime"],
                        "timestamp": active_trade["openedAt"],
                        "rationale": active_trade.get("rationale") or "Active trade locked until TP or SL is hit."
                    }
                elif trade_log.get("dailyLimitReached"):
                    now_ts = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
                    result["executionPlan"] = {
                        "setupType": "NEUTRAL",
                        "status": "DAILY_LIMIT_REACHED",
                        "htfZone": "Max 2 Trades / Day",
                        "ltfTrigger": "Daily Target Completed",
                        "tf": current_tf,
                        "entryPrice": result.get("currentPrice", 0.0),
                        "stopLoss": result.get("currentPrice", 0.0),
                        "takeProfit": result.get("currentPrice", 0.0),
                        "riskReward": "—",
                        "triggerTime": now_ts,
                        "timestamp": now_ts,
                        "rationale": "Daily quota reached (2/2 high-accuracy trades taken today). System locked to protect capital."
                    }
                elif trade_log.get("inCooldown"):
                    now_ts = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
                    rem = trade_log.get("cooldownRemainingMins", 20)
                    result["executionPlan"] = {
                        "setupType": "NEUTRAL",
                        "status": "COOLDOWN_ACTIVE",
                        "htfZone": "Post-Trade Cooldown",
                        "ltfTrigger": f"Wait {rem}m",
                        "tf": current_tf,
                        "entryPrice": result.get("currentPrice", 0.0),
                        "stopLoss": result.get("currentPrice", 0.0),
                        "takeProfit": result.get("currentPrice", 0.0),
                        "riskReward": "—",
                        "triggerTime": now_ts,
                        "timestamp": now_ts,
                        "rationale": f"Cooling down ({rem}m remaining) after previous trade to prevent whipsaw flips."
                    }
                result["tradeLog"] = trade_log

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

