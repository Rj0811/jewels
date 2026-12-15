"""
Unified Jewels HTTP Server & Quant Analysis API.
Serves the Jewels Web Dashboard and provides a high-performance REST API
backed directly by the Python ict_smc_system quant engine.
"""

import os
import sys
import time
import threading
import datetime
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
from ict_smc_system.trade_logger import TradeLogger, resolve_paper_symbol
from ict_smc_system.telegram_bot import telegram_notifier

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("JewelsServer")


def is_allowed_delta_proxy_url(target_url):
    """Return True only for the public Delta market-data URLs used by Jewels."""
    try:
        parsed = urllib.parse.urlparse(target_url)
        allowed_hosts = {"api.india.delta.exchange", "api.delta.exchange"}
        if (
            parsed.scheme != "https"
            or (parsed.hostname or "").lower() not in allowed_hosts
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 443)
            or parsed.fragment
        ):
            return False
        if parsed.path == "/v2/history/candles":
            return True
        parts = parsed.path.split("/")
        return (
            len(parts) == 4
            and parts[1:3] == ["v2", "tickers"]
            and bool(parts[3])
            and all(ch.isalnum() or ch in "_-" for ch in parts[3])
        )
    except (TypeError, ValueError):
        return False

# Initialize Python Quant Analyzer & Persistent Trade Logger Singletons
analyzer = QuantAnalyzer()
trade_logger = TradeLogger(os.path.join(BASE_DIR, "logs", "trades.json"))
scanner_status = {"active": False, "scanCount": 0, "lastScanAt": None, "lastScanPrice": None, "lastPlaybook": None}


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
                "message": "Unified Quant Engine Connected",
                "scanner": dict(scanner_status),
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

                # This proxy is only for the two public Delta API hosts and the
                # market-data endpoints used by the dashboard. Reject arbitrary
                # destinations to prevent SSRF against local/cloud services.
                if not is_allowed_delta_proxy_url(target_url):
                    self.send_response(403)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"status":"error","message":"Proxy destination not allowed"}')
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

        # Trade Log API (includes per-strategy shadow stats & trades)
        if self.path == "/api/trades":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            resp = {"status": "ok", **trade_logger.get_summary()}
            self.wfile.write(json.dumps(resp).encode("utf-8"))
            return

        # Dedicated Per-Strategy Performance API
        if self.path == "/api/strategies":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            summary = trade_logger.get_summary()
            resp = {
                "status": "ok",
                "strategyStats": summary.get("strategyStats", []),
                "strategyTrades": summary.get("strategyTrades", []),
                "executedStrategyStats": summary.get("executedStrategyStats", []),
            }
            self.wfile.write(json.dumps(resp).encode("utf-8"))
            return

        # Telegram Bot Status API
        if self.path == "/api/telegram/status":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            resp = {"status": "ok", **telegram_notifier.get_status()}
            self.wfile.write(json.dumps(resp).encode("utf-8"))
            return

        # Telegram Auto-Detect Chat ID from /start update
        if self.path == "/api/telegram/detect_chat":
            detected = telegram_notifier.detect_chat_id_from_updates()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if detected:
                chat_id, user_label = detected
                resp = {"status": "ok", "chatId": chat_id, "user": user_label}
            else:
                resp = {"status": "none", "message": "No messages received yet. Send /start to the bot first."}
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

    def _is_local_request(self):
        """Reject cross-origin browser writes while allowing local, IP, and Cloudflare tunnel requests."""
        host = (self.headers.get("Host") or "").split(":", 1)[0].lower()
        is_allowed_host = (
            host in {"127.0.0.1", "localhost", "161.33.160.34"}
            or host.endswith(".trycloudflare.com")
            or host.endswith(".cloudflare.com")
        )
        if not is_allowed_host:
            return False

        origin = self.headers.get("Origin")
        if origin:
            parsed_origin = urllib.parse.urlparse(origin)
            origin_host = (parsed_origin.hostname or "").lower()
            if (
                parsed_origin.scheme not in {"http", "https"}
                or (
                    origin_host != host
                    and origin_host not in {"127.0.0.1", "localhost", "161.33.160.34"}
                    and not origin_host.endswith(".trycloudflare.com")
                    and not origin_host.endswith(".cloudflare.com")
                )
            ):
                return False

        fetch_site = (self.headers.get("Sec-Fetch-Site") or "").lower()
        if fetch_site == "cross-site":
            return False
        return True

    def do_POST(self):
        if not self._is_local_request():
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"error","message":"Cross-origin or non-local request rejected"}')
            return
        if self.path == "/api/trades/clear":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            resp = {"status": "ok", **trade_logger.clear()}
            self.wfile.write(json.dumps(resp).encode("utf-8"))
            return

        # Telegram Configuration Endpoint
        if self.path == "/api/telegram/config":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8")
                payload = json.loads(body) if body else {}
                bot_token = payload.get("bot_token", "")
                chat_id = payload.get("chat_id", "")
                enabled = payload.get("enabled", True)
                ok = telegram_notifier.save_config(bot_token, chat_id, enabled)
                self.send_response(200 if ok else 500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                resp = {"status": "ok" if ok else "error", **telegram_notifier.get_status()}
                self.wfile.write(json.dumps(resp).encode("utf-8"))
            except Exception as e:
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "message": str(e)}).encode("utf-8"))
            return

        # Telegram Test Message Ping
        if self.path == "/api/telegram/test":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length).decode("utf-8") if content_length > 0 else "{}"
                payload = json.loads(body) if body else {}
                custom_msg = payload.get("message")

                test_text = custom_msg or (
                    "💎 <b>JEWELS PRO — TELEGRAM TEST ALERT</b>\n"
                    "══════════════════════════════════\n"
                    "✓ <b>Institutional Execution Bot Connected!</b>\n"
                    "🕒 <b>Status:</b> Live Execution Stream Active\n"
                    "📊 <b>Engine:</b> Python ICT / SMC / MSNR Quant Core\n"
                    "══════════════════════════════════"
                )
                success, msg = telegram_notifier.send_message_sync(test_text)
                self.send_response(200 if success else 400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                resp = {"status": "ok" if success else "error", "message": msg, "delivered": success}
                self.wfile.write(json.dumps(resp).encode("utf-8"))
            except Exception as e:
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

                # XAUTUSD is the confirmed dashboard default; JEWELS_SYMBOL can override it.
                # Tracking remains off if the selected dashboard symbol does not match.
                symbol = resolve_paper_symbol(payload.get("symbol"))
                candles = payload.get("candles", [])
                candles_by_tf = payload.get("candlesByTF", {})
                current_tf = payload.get("currentTF", "15m")

                # Run Python Quant Engine
                result = analyzer.run_full_analysis(candles, candles_by_tf, current_tf)

                # Update open trade outcomes on live price; open new setups only from closed bars
                kz_session = result.get("ict", {}).get("killZones", {}).get("currentSession", "Off-Session")
                if symbol:
                    now_ts = int(time.time())
                    closed_plan = (
                        None
                        if _is_forming_signal(result.get("executionPlan"), current_tf, now_ts)
                        else result.get("executionPlan")
                    )
                    closed_sigs = [
                        s for s in (result.get("strategySignals") or [])
                        if not _is_forming_signal(s, s.get("executionTimeframe") or current_tf, now_ts)
                    ]
                    trade_log = trade_logger.process_analysis(
                        symbol=symbol,
                        current_tf=current_tf,
                        current_price=result.get("currentPrice", 0.0),
                        candles=candles,
                        execution_plan=closed_plan,
                        kill_zone=kz_session,
                        strategy_signals=closed_sigs,
                    )
                else:
                    trade_log = {
                        "activeTrade": None,
                        "trackingEnabled": False,
                        "message": "Paper-trade tracking is disabled until JEWELS_SYMBOL is configured and matches the selected Delta instrument."
                    }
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


TF_SECONDS = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "2h": 7200,
    "4h": 14400,
    "1d": 86400,
}


def _closed_candles(candles, tf: str, now_sec: int = None):
    """Drop trailing still-forming bar (0 <= now - bar_open < tf_sec) before signal evaluation."""
    if not candles:
        return []
    tf_sec = TF_SECONDS.get(str(tf or "").lower(), 0)
    if tf_sec <= 0:
        return list(candles)
    now_ts = int(time.time()) if now_sec is None else int(now_sec)
    out = list(candles)
    while len(out) > 2:
        try:
            bar_open = int(float(out[-1].get("time", 0)))
        except (TypeError, ValueError):
            break
        if 0 <= (now_ts - bar_open) < tf_sec:
            out.pop()
        else:
            break
    return out


def _is_forming_signal(signal_dict, fallback_tf: str, now_sec: int = None) -> bool:
    """True when a TRIGGERED signal timestamp still belongs to an unclosed forming candle."""
    if not isinstance(signal_dict, dict):
        return False
    status = str(signal_dict.get("status", ""))
    if not status.startswith("TRIGGERED"):
        return False
    tf = str(signal_dict.get("executionTimeframe") or signal_dict.get("tf") or fallback_tf or "").lower()
    tf_sec = TF_SECONDS.get(tf, 0)
    if tf_sec <= 0:
        return False
    raw_t = signal_dict.get("triggerTime") or signal_dict.get("timestamp")
    try:
        bar_open = int(float(raw_t))
        if bar_open > 1e14:
            bar_open = int(bar_open / 1_000_000)
        elif bar_open > 1e11:
            bar_open = int(bar_open / 1_000)
    except (TypeError, ValueError):
        return False
    now_ts = int(time.time()) if now_sec is None else int(now_sec)
    return 0 <= (now_ts - bar_open) < tf_sec


def _fetch_delta_candles(resolution: str, lookback_mins: int, symbol: str = "MARK:XAUTUSD"):
    """Fetch sorted OHLCV candles from Delta Exchange for background 24/7 scanning."""
    end = int(time.time())
    start = end - lookback_mins * 60
    encoded_sym = urllib.parse.quote(symbol, safe="")
    for host in ("https://api.india.delta.exchange", "https://api.delta.exchange"):
        url = f"{host}/v2/history/candles?resolution={resolution}&symbol={encoded_sym}&start={start}&end={end}"
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 JewelsScanner/1.0", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                rows = payload.get("result") or []
                if rows:
                    return sorted(rows, key=lambda x: x.get("time", 0))
        except Exception as exc:
            logger.debug(f"Delta fetch fallback ({host} {resolution}): {exc}")
    return []


def _background_scanner_loop(interval_seconds: int = 60):
    """Continuously scan XAUTUSD in the background so signals & Telegram alerts run 24/7."""
    symbol = (os.environ.get("JEWELS_SYMBOL") or "XAUTUSD").strip().upper()
    delta_sym = f"MARK:{symbol}"
    scanner_status["active"] = True
    logger.info(f"24/7 Background Scanner started for {symbol} (every {interval_seconds}s)")
    time.sleep(5)
    while True:
        try:
            c1 = _fetch_delta_candles("1m", 240, delta_sym)
            c3 = _fetch_delta_candles("3m", 600, delta_sym)
            c5 = _fetch_delta_candles("5m", 1500, delta_sym)
            c15 = _fetch_delta_candles("15m", 10000, delta_sym)
            c1h = _fetch_delta_candles("1h", 30000, delta_sym)
            c4h = _fetch_delta_candles("4h", 120000, delta_sym)
            c1d = _fetch_delta_candles("1d", 400000, delta_sym)

            if len(c5) >= 20:
                now_ts = int(time.time())
                live_price = float(c5[-1].get("close", 0.0))
                closed_5m = _closed_candles(c5, "5m", now_ts)
                closed_15m = _closed_candles(c15, "15m", now_ts)
                closed_1h = _closed_candles(c1h, "1h", now_ts)
                closed_4h = _closed_candles(c4h, "4h", now_ts)
                closed_1d = _closed_candles(c1d, "1d", now_ts)
                candles_by_tf = {
                    "5m": closed_5m,
                    "15m": closed_15m,
                    "1h": closed_1h,
                    "4h": closed_4h,
                    "1d": closed_1d,
                }
                if len(c3) >= 10:
                    candles_by_tf["3m"] = _closed_candles(c3, "3m", now_ts)
                if len(c1) >= 10:
                    candles_by_tf["1m"] = _closed_candles(c1, "1m", now_ts)

                result = analyzer.run_full_analysis(closed_5m, candles_by_tf, "5m")
                kz_session = result.get("ict", {}).get("killZones", {}).get("currentSession", "Off-Session")
                pb = (result.get("proTraderContext") or {}).get("activePlaybook")
                scanner_status["scanCount"] += 1
                scanner_status["lastScanAt"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                scanner_status["lastScanPrice"] = round(live_price, 4)
                scanner_status["lastPlaybook"] = pb
                # Update open TP1/CTC/Trail/SL on live bars & live price; new signals come strictly from closed bars
                trade_logger.process_analysis(
                    symbol=symbol,
                    current_tf="5m",
                    current_price=live_price,
                    candles=c5,
                    execution_plan=result.get("executionPlan"),
                    kill_zone=kz_session,
                    strategy_signals=result.get("strategySignals", []),
                )
        except Exception as exc:
            logger.warning(f"Background scanner cycle error: {exc}")
        time.sleep(interval_seconds)


def run_server(port: int = 3000):
    scanner_thread = threading.Thread(target=_background_scanner_loop, kwargs={"interval_seconds": 60}, daemon=True)
    scanner_thread.start()
    server_address = ("0.0.0.0", port)
    httpd = ThreadingHTTPServer(server_address, JewelsRequestHandler)
    logger.info(f"JEWELS Unified Quant Server running at http://0.0.0.0:{port}/jewels/index.html")
    logger.info(f"API Endpoint active at http://localhost:{port}/api/analyze")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down server...")
        httpd.server_close()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 3000
    run_server(port)

