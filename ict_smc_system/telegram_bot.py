"""
Telegram Notification Engine for Institutional Trade Executions.
Provides real-time dispatch of trade entries, TP1 milestones, breakeven moves,
and closed trade outcomes to a configured Telegram channel or private chat.
"""

import os
import sys
import json
import logging
import threading
import urllib.request
import urllib.parse
import urllib.error
from typing import Dict, Any, Optional, Tuple

logger = logging.getLogger("TelegramNotifier")


class TelegramNotifier:
    """
    Thread-safe, non-blocking Telegram alert dispatcher for institutional order flow executions.
    """

    def __init__(self, config_path: Optional[str] = None):
        self.root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.config_path = config_path or os.path.join(self.root_dir, "telegram_config.json")
        self.env_path = os.path.join(self.root_dir, ".env")
        self._lock = threading.Lock()
        self.bot_token: Optional[str] = None
        self.chat_id: Optional[str] = None
        self.enabled: bool = False
        self.reload_config()

    def _read_env_file(self) -> Dict[str, str]:
        env_vars: Dict[str, str] = {}
        if os.path.exists(self.env_path):
            try:
                with open(self.env_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#") and "=" in line:
                            k, v = line.split("=", 1)
                            env_vars[k.strip()] = v.strip().strip('"').strip("'")
            except Exception as e:
                logger.warning(f"Error reading .env: {e}")
        return env_vars

    def reload_config(self):
        """Loads configuration from environment variables, .env, or telegram_config.json."""
        with self._lock:
            token = os.environ.get("TELEGRAM_BOT_TOKEN")
            chat = os.environ.get("TELEGRAM_CHAT_ID")
            enabled = True

            # 1. Fallback to .env
            env_vars = self._read_env_file()
            if not token:
                token = env_vars.get("TELEGRAM_BOT_TOKEN")
            if not chat:
                chat = env_vars.get("TELEGRAM_CHAT_ID")

            # 2. Fallback to telegram_config.json
            if os.path.exists(self.config_path):
                try:
                    with open(self.config_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                        if isinstance(data, dict):
                            if not token:
                                token = data.get("bot_token") or data.get("token")
                            if not chat:
                                chat = data.get("chat_id")
                            if "enabled" in data:
                                enabled = bool(data.get("enabled"))
                except Exception as e:
                    logger.warning(f"Error reading {self.config_path}: {e}")

            self.bot_token = token.strip() if token else None
            self.chat_id = str(chat).strip() if chat else None
            self.enabled = bool(self.bot_token and self.chat_id and enabled)

            if self.enabled:
                logger.info("✓ Telegram Notifier ACTIVE (Configured)")
            else:
                logger.info("ℹ Telegram Notifier STANDBY (Awaiting bot_token and chat_id)")

    def save_config(self, bot_token: str, chat_id: str, enabled: bool = True) -> bool:
        """Saves configuration to telegram_config.json and updates active credentials."""
        with self._lock:
            payload = {
                "bot_token": bot_token.strip(),
                "chat_id": str(chat_id).strip(),
                "enabled": enabled
            }
            try:
                with open(self.config_path, "w", encoding="utf-8") as f:
                    json.dump(payload, f, indent=2)
                self.bot_token = payload["bot_token"]
                self.chat_id = payload["chat_id"]
                self.enabled = bool(self.bot_token and self.chat_id and enabled)
                return True
            except Exception as e:
                logger.error(f"Failed to save telegram config: {e}")
                return False

    def get_status(self) -> Dict[str, Any]:
        """Returns safe status without exposing full bot token."""
        masked_token = None
        if self.bot_token:
            prefix = self.bot_token[:6] if len(self.bot_token) >= 6 else self.bot_token
            masked_token = f"{prefix}..."
        return {
            "configured": bool(self.bot_token and self.chat_id),
            "enabled": self.enabled,
            "hasToken": bool(self.bot_token),
            "hasChatId": bool(self.chat_id),
            "maskedToken": masked_token,
            "chatId": self.chat_id
        }

    def detect_chat_id_from_updates(self) -> Optional[Tuple[str, str]]:
        """
        Polls getUpdates to find the chat ID and username/name of the latest
        user who sent /start or messaged the bot.
        """
        if not self.bot_token:
            return None
        url = f"https://api.telegram.org/bot{self.bot_token}/getUpdates"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "JewelsTradingBot/1.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                results = data.get("result", [])
                if not results:
                    return None
                last_msg = results[-1].get("message") or results[-1].get("channel_post") or {}
                chat = last_msg.get("chat", {})
                chat_id = str(chat.get("id")) if chat.get("id") is not None else None
                user_label = chat.get("username") or chat.get("first_name") or chat_id
                if chat_id:
                    return chat_id, user_label
        except Exception as e:
            logger.error(f"Error checking updates: {e}")
        return None

    def send_message_sync(self, text: str, parse_mode: str = "HTML") -> Tuple[bool, str]:
        """Synchronously delivers a message to Telegram (useful for connection testing)."""
        if not self.bot_token or not self.chat_id:
            return False, "Telegram Bot Token or Chat ID not configured."

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True
        }

        try:
            req_data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=req_data,
                headers={"Content-Type": "application/json", "User-Agent": "JewelsTradingBot/1.0"}
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                if resp.status == 200:
                    return True, "Message delivered successfully."
                return False, f"HTTP Status {resp.status}"
        except urllib.error.HTTPError as e:
            try:
                err_body = e.read().decode("utf-8")
                err_json = json.loads(err_body)
                desc = err_json.get("description", e.reason)
            except Exception:
                desc = e.reason
            logger.error(f"Telegram HTTP Error {e.code}: {desc}")
            return False, f"Telegram API Error: {desc}"
        except Exception as e:
            logger.error(f"Telegram connection error: {e}")
            return False, f"Network Error: {str(e)}"

    def send_message(self, text: str, parse_mode: str = "HTML"):
        """Non-blocking background message dispatch."""
        if not self.enabled:
            return
        threading.Thread(
            target=self.send_message_sync,
            args=(text, parse_mode),
            daemon=True
        ).start()

    # ══════════════════════════════════════════════════════════════
    # Institutional Execution Alert Templates
    # ══════════════════════════════════════════════════════════════

    def notify_trade_opened(self, trade: Dict[str, Any]):
        """Dispatches an institutional execution signal alert."""
        if not self.enabled:
            return

        direction = trade.get("direction", "LONG").upper()
        symbol = trade.get("symbol", "PAXGUSD")
        entry = float(trade.get("entryPrice", 0.0))
        sl = float(trade.get("stopLoss", 0.0))
        tp = float(trade.get("takeProfit", 0.0))
        rr = float(trade.get("riskReward", 0.0))
        tf = trade.get("timeframe", "5m")
        htf_zone = trade.get("htfZone", "HTF POI")
        ltf_trigger = trade.get("ltfTrigger", f"{tf} CHoCH")
        kill_zone = trade.get("killZone", "Session")
        rationale = trade.get("rationale", "")

        is_long = direction == "LONG"
        dir_icon = "🟢" if is_long else "🔴"
        dir_badge = "LONG / BUY" if is_long else "SHORT / SELL"
        risk_pts = abs(entry - sl)
        tp1_r = float(trade.get("tp1RTarget", 1.0))
        trail_trig_r = float(trade.get("trailTriggerR", 1.5))
        trail_lock_r = float(trade.get("trailLockR", 1.0))
        tp1_target = (entry + (risk_pts * tp1_r)) if is_long else (entry - (risk_pts * tp1_r))
        trail_trig_px = (entry + (risk_pts * trail_trig_r)) if is_long else (entry - (risk_pts * trail_trig_r))

        if rr > tp1_r:
            tp_lines = f"⚡ <b>TP1 (50% + CTC):</b> <code>{tp1_target:,.4f}</code> (+{tp1_r:.2f} R)\n"
            if trail_trig_r > tp1_r and rr > trail_trig_r:
                tp_lines += f"📈 <b>Trail SL (+{trail_lock_r:.2f} R):</b> at +{trail_trig_r:.2f} R (<code>{trail_trig_px:,.4f}</code>)\n"
            tp_lines += f"🏁 <b>TP2 (Final Target):</b> <code>{tp:,.4f}</code> (+{rr:.2f} R)\n"
        else:
            tp_lines = f"🏁 <b>Take Profit (TP):</b> <code>{tp:,.4f}</code> (+{rr:.2f} R)\n"

        msg = (
            f"💎 <b>JEWELS PRO — NEW EXECUTION ALERT</b>\n"
            f"══════════════════════════════════\n"
            f"🪙 <b>Symbol:</b> #{symbol}\n"
            f"📈 <b>Action:</b> {dir_icon} <b>{dir_badge}</b>\n"
            f"⏱ <b>Timeframe:</b> {tf} (Execution Frame)\n"
            f"\n"
            f"🎯 <b>Entry Price:</b> <code>{entry:,.4f}</code>\n"
            f"🛑 <b>Invalidation (SL):</b> <code>{sl:,.4f}</code> (Risk: {risk_pts:,.2f} pts)\n"
            f"{tp_lines}"
            f"⚖️ <b>Planned R:R:</b> <code>1 : {rr:.2f}</code>\n"
            f"\n"
            f"🏛 <b>HTF POI:</b> {htf_zone}\n"
            f"⚡ <b>Trigger:</b> {ltf_trigger}\n"
            f"🕒 <b>Session:</b> {kill_zone}\n"
        )
        if rationale:
            msg += f"\n📝 <i>{rationale}</i>\n"
        msg += f"══════════════════════════════════"

        self.send_message(msg)

    def notify_tp1_secured(self, trade: Dict[str, Any], tp1_price: float):
        """Dispatches alert when TP1 is hit and SL is moved to CTC (Breakeven)."""
        if not self.enabled:
            return

        direction = trade.get("direction", "LONG").upper()
        symbol = trade.get("symbol", "PAXGUSD")
        entry = float(trade.get("entryPrice", 0.0))
        tp2 = float(trade.get("takeProfit", 0.0))
        tp1_r = float(trade.get("tp1RTarget", 1.0))
        dir_icon = "🟢" if direction == "LONG" else "🔴"

        msg = (
            f"💎 <b>JEWELS PRO — TRADE UPDATE</b>\n"
            f"══════════════════════════════════\n"
            f"🪙 <b>Symbol:</b> #{symbol} ({dir_icon} {direction})\n"
            f"🎯 <b>Milestone:</b> ⚡ <b>TP1 HIT (+{tp1_r:.2f} R SECURED)</b>\n"
            f"\n"
            f"💰 <b>Partial Profit:</b> 50% Closed @ <code>{tp1_price:,.4f}</code>\n"
            f"🛡 <b>Capital Protection:</b> Stop Loss moved to <b>CTC / Entry</b> (<code>{entry:,.4f}</code>)\n"
            f"🏃 <b>Runner:</b> 50% trailing for TP2 Target (<code>{tp2:,.4f}</code>)\n"
            f"\n"
            f"✅ <i>Cost-to-cost protected — Trade is now 100% Risk-Free!</i>\n"
            f"══════════════════════════════════"
        )
        self.send_message(msg)

    def notify_trail_locked(self, trade: Dict[str, Any], trigger_price: float, new_sl: float):
        """Dispatches alert when step-trail locks +1.0R after price hits +1.5R."""
        if not self.enabled:
            return

        direction = trade.get("direction", "LONG").upper()
        symbol = trade.get("symbol", "PAXGUSD")
        tp2 = float(trade.get("takeProfit", 0.0))
        trail_trig_r = float(trade.get("trailTriggerR", 1.5))
        trail_lock_r = float(trade.get("trailLockR", 1.0))
        dir_icon = "🟢" if direction == "LONG" else "🔴"

        msg = (
            f"💎 <b>JEWELS PRO — TRAIL LOCKED</b>\n"
            f"══════════════════════════════════\n"
            f"🪙 <b>Symbol:</b> #{symbol} ({dir_icon} {direction})\n"
            f"📈 <b>Milestone:</b> +{trail_trig_r:.2f} R reached @ <code>{trigger_price:,.4f}</code>\n"
            f"\n"
            f"🛡 <b>Trailed Stop Loss:</b> Locked at <b>+{trail_lock_r:.2f} R</b> (<code>{new_sl:,.4f}</code>)\n"
            f"🏁 <b>Runner Target:</b> Holding remaining 50% for TP2 (<code>{tp2:,.4f}</code>)\n"
            f"══════════════════════════════════"
        )
        self.send_message(msg)

    def notify_trade_closed(self, trade: Dict[str, Any]):
        """Dispatches alert when a trade is fully completed (TP, Trail, CTC, or SL)."""
        if not self.enabled:
            return

        direction = trade.get("direction", "LONG").upper()
        symbol = trade.get("symbol", "PAXGUSD")
        entry = float(trade.get("entryPrice", 0.0))
        exit_p = float(trade.get("exitPrice") or trade.get("currentPrice") or entry)
        status = trade.get("status", "CLOSED")
        pnl_r = float(trade.get("pnlR", 0.0))
        tp1_r = float(trade.get("tp1RTarget", 1.0))
        trail_lock_r = float(trade.get("trailLockR", 1.0))

        dir_icon = "🟢" if direction == "LONG" else "🔴"

        if status == "TP_HIT" or status == "FULL_TAKE_PROFIT":
            header = "🏆 <b>FULL TAKE PROFIT HIT</b>"
            color = "🟢"
            r_str = f"+{abs(pnl_r):.2f} R"
            note = "Textbook institutional expansion reached final liquidity target!"
        elif status == "PARTIAL_TP1_TRAIL":
            header = "🛡️ <b>TRAILED PROFIT LOCKED</b>"
            color = "🟢"
            r_str = f"{pnl_r:+.2f} R"
            note = f"50% booked at +{tp1_r:.2f}R, runner closed at +{trail_lock_r:.2f}R trailed stop!"
        elif status == "PARTIAL_TP1_BE" or "BREAKEVEN" in status:
            header = "✅ <b>TP1 SECURED + CTC RUNNER</b>"
            color = "🔵"
            r_str = f"{pnl_r:+.2f} R"
            note = f"50% locked at +{tp1_r:.2f}R, runner closed at CTC (Breakeven). Profit preserved!"
        elif status == "SL_HIT" or status == "STOP_LOSS":
            header = "❌ <b>STOP LOSS HIT</b>"
            color = "🔴"
            r_str = "-1.00 R"
            note = "Strict scalp invalidation preserved capital. Ready for next setup."
        else:
            header = f"ℹ️ <b>TRADE CLOSED ({status})</b>"
            color = "⚪"
            r_str = f"{pnl_r:+.2f} R"
            note = "Trade closed per system rules."

        msg = (
            f"💎 <b>JEWELS PRO — TRADE CLOSED</b>\n"
            f"══════════════════════════════════\n"
            f"🪙 <b>Symbol:</b> #{symbol} ({dir_icon} {direction})\n"
            f"🏁 <b>Outcome:</b> {color} {header}\n"
            f"\n"
            f"🎯 <b>Entry:</b> <code>{entry:,.4f}</code>\n"
            f"🏁 <b>Exit:</b> <code>{exit_p:,.4f}</code>\n"
            f"📈 <b>Net Return:</b> <b>{r_str}</b>\n"
            f"\n"
            f"📝 <i>{note}</i>\n"
            f"══════════════════════════════════"
        )
        self.send_message(msg)


# Global Singleton Instance
telegram_notifier = TelegramNotifier()

