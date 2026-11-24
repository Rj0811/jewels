"""
Persistent Trade Logger for JEWELS Execution Model.
Logs triggered setups, deduplicates repeat analysis cycles, and tracks
live TP / SL outcomes against incoming market candles.
"""

import os
import json
import uuid
import datetime
import threading
from typing import Dict, List, Any, Optional

from .telegram_bot import telegram_notifier


def resolve_paper_symbol(requested_symbol: Optional[str], configured_symbol: Optional[str] = None) -> str:
    """Return the configured paper symbol only when it matches the dashboard selection.

    XAUTUSD is the confirmed Jewels dashboard default. Deployments may override it
    with JEWELS_SYMBOL; a different selected instrument never inherits that default.
    """
    configured = (configured_symbol or os.environ.get("JEWELS_SYMBOL") or "XAUTUSD").strip().upper()
    requested = (requested_symbol or "").strip().upper()
    return configured if requested and requested == configured else ""


class TradeLogger:
    """Thread-safe JSON trade journal with automatic TP/SL outcome tracking."""

    TP1_R_TARGET = 2.0
    TP1_POSITION_FRACTION = 0.5

    @staticmethod
    def _paper_cost_config() -> Dict[str, float]:
        """Configurable USD-notional paper cost assumptions; contract sizing is not inferred."""
        def env_rate(name: str, default: float) -> float:
            try:
                value = float(os.environ.get(name, default))
                return value if value >= 0 else default
            except (TypeError, ValueError):
                return default

        return {
            "notional_usd": env_rate("JEWELS_PAPER_NOTIONAL_USD", 1000.0),
            "taker_fee_rate": env_rate("JEWELS_TAKER_FEE_RATE", 0.0001),
            "maker_fee_rate": env_rate("JEWELS_MAKER_FEE_RATE", 0.0001),
            "gst_rate": env_rate("JEWELS_FEE_GST_RATE", 0.18),
        }

    @staticmethod
    def _fee_usd(notional: float, rate: float, gst_rate: float) -> float:
        return max(0.0, float(notional)) * max(0.0, float(rate)) * (1.0 + max(0.0, float(gst_rate)))

    def __init__(self, log_file: str):
        self.log_file = log_file
        self._lock = threading.Lock()
        self._ensure_dir()

    def _ensure_dir(self):
        parent = os.path.dirname(self.log_file)
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)

    def _load(self) -> List[Dict[str, Any]]:
        if not os.path.exists(self.log_file):
            return []
        try:
            with open(self.log_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save(self, trades: List[Dict[str, Any]]):
        self._ensure_dir()
        tmp_path = f"{self.log_file}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(trades[-500:], f, indent=2)
        os.replace(tmp_path, self.log_file)

    @staticmethod
    def _to_sec(t: Any) -> int:
        try:
            val = float(t)
            if val > 1e14:  # microseconds
                return int(val / 1_000_000)
            if val > 1e11:  # milliseconds
                return int(val / 1_000)
            return int(val)
        except Exception:
            return 0

    @staticmethod
    def _parse_rr(rr_val: Any, entry: float, sl: float, tp: float) -> float:
        try:
            if isinstance(rr_val, (int, float)):
                return round(float(rr_val), 2)
            if isinstance(rr_val, str):
                cleaned = rr_val.upper().replace("R", "").strip()
                return round(float(cleaned), 2)
        except Exception:
            pass
        risk = abs(entry - sl)
        if risk > 0:
            return round(abs(tp - entry) / risk, 2)
        return 0.0

    def _update_open_trades(
        self,
        trades: List[Dict[str, Any]],
        symbol: str,
        candles: List[Dict[str, Any]],
        current_price: float
    ) -> bool:
        """Evaluates OPEN trades for symbol against candles post-entry & live price."""
        changed = False
        now_sec = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

        for tr in trades:
            if tr.get("status") != "OPEN" or tr.get("symbol") != symbol:
                continue

            entry = float(tr.get("entryPrice", 0))
            sl = float(tr.get("stopLoss", 0))
            tp = float(tr.get("takeProfit", 0))
            direction = tr.get("direction", "LONG")
            opened_sec = int(tr.get("openedAt", 0))
            rr_num = float(tr.get("riskReward", 0))

            if entry <= 0 or sl <= 0 or tp <= 0:
                continue

            # Scan candles from when trade was opened (or current price fallback)
            # Entry is recorded at the signal candle close. Never replay that
            # candle's earlier OHLC range against a trade not yet open.
            post_candles = [
                c for c in (candles or [])
                if self._to_sec(c.get("time")) > opened_sec
            ]

            outcome = None
            exit_p = None
            close_sec = now_sec

            init_risk = abs(entry - sl)
            tp1_target = (entry + init_risk * self.TP1_R_TARGET) if direction == "LONG" else (entry - init_risk * self.TP1_R_TARGET)
            tp1_hit = tr.get("tp1Hit", False)
            tp1_just_triggered = False

            for c in post_candles:
                h = float(c.get("high", current_price))
                l = float(c.get("low", current_price))
                ct = self._to_sec(c.get("time")) or now_sec

                if direction == "LONG":
                    active_sl = float(tr.get("stopLoss", sl))
                    # OHLC cannot reveal intrabar ordering: if stop and TP1
                    # share a candle, conservatively assume the stop happened first.
                    if l <= active_sl:
                        outcome, exit_p, close_sec = "SL_HIT", active_sl, ct
                        break
                    if not tp1_hit and h >= tp1_target:
                        tp1_hit = True
                        tr["tp1Hit"] = True
                        tr["tp1HitAt"] = ct
                        tr["stopLoss"] = entry
                        qty = float(tr.get("paperQuantity", 0.0))
                        tp1_notional = qty * tp1_target * self.TP1_POSITION_FRACTION
                        tr["tp1ExitFeeUsd"] = self._fee_usd(
                            tp1_notional,
                            float(tr.get("feeRateExit", 0.0005)),
                            float(tr.get("feeGstRate", 0.18)),
                        )
                        tp1_just_triggered = True
                        changed = True
                    if h >= tp:
                        outcome, exit_p, close_sec = "TP_HIT", tp, ct
                        break
                else:
                    active_sl = float(tr.get("stopLoss", sl))
                    if h >= active_sl:
                        outcome, exit_p, close_sec = "SL_HIT", active_sl, ct
                        break
                    if not tp1_hit and l <= tp1_target:
                        tp1_hit = True
                        tr["tp1Hit"] = True
                        tr["tp1HitAt"] = ct
                        tr["stopLoss"] = entry
                        qty = float(tr.get("paperQuantity", 0.0))
                        tp1_notional = qty * tp1_target * self.TP1_POSITION_FRACTION
                        tr["tp1ExitFeeUsd"] = self._fee_usd(
                            tp1_notional,
                            float(tr.get("feeRateExit", 0.0005)),
                            float(tr.get("feeGstRate", 0.18)),
                        )
                        tp1_just_triggered = True
                        changed = True
                    if l <= tp:
                        outcome, exit_p, close_sec = "TP_HIT", tp, ct
                        break

            if outcome is None and current_price > 0:
                cur_sl = float(tr.get("stopLoss", sl))
                if direction == "LONG":
                    if current_price <= cur_sl:
                        outcome, exit_p = "SL_HIT", cur_sl
                    elif current_price >= tp:
                        outcome, exit_p = "TP_HIT", tp
                else:
                    if current_price >= cur_sl:
                        outcome, exit_p = "SL_HIT", cur_sl
                    elif current_price <= tp:
                        outcome, exit_p = "TP_HIT", tp

            if tp1_just_triggered and not outcome:
                telegram_notifier.notify_tp1_secured(tr, tp1_target)

            if outcome:
                tr["status"] = "PARTIAL_TP1_BE" if outcome == "SL_HIT" and tp1_hit else outcome
                tr["exitPrice"] = round(float(exit_p), 4)

                # Gross R includes the 50% scale-out at +2R and the remaining exit.
                # Fees are estimates on the configured paper notional, not exchange fills.
                if tp1_hit:
                    gross_r = self.TP1_POSITION_FRACTION * self.TP1_R_TARGET
                    if outcome == "TP_HIT":
                        gross_r += (1.0 - self.TP1_POSITION_FRACTION) * abs(rr_num)
                else:
                    gross_r = -1.0 if outcome == "SL_HIT" else abs(rr_num)

                qty = float(tr.get("paperQuantity", 0.0))
                remaining_fraction = 1.0 - self.TP1_POSITION_FRACTION if tp1_hit else 1.0
                exit_notional = qty * float(exit_p) * remaining_fraction
                exit_fee = self._fee_usd(
                    exit_notional,
                    float(tr.get("feeRateExit", 0.0005)),
                    float(tr.get("feeGstRate", 0.18)),
                )
                tr["exitFeeUsd"] = round(exit_fee, 8)
                total_fees = float(tr.get("entryFeeUsd", 0.0)) + float(tr.get("tp1ExitFeeUsd", 0.0)) + exit_fee
                risk_usd = abs(entry - sl) * qty
                gross_pnl_usd = gross_r * risk_usd
                net_pnl_usd = gross_pnl_usd - total_fees
                tr["grossPnlR"] = round(gross_r, 4)
                tr["pnlR"] = round(gross_r, 4)  # legacy gross-R field
                tr["feesUsd"] = round(total_fees, 6)
                tr["grossPnlUsd"] = round(gross_pnl_usd, 6)
                tr["netPnlUsd"] = round(net_pnl_usd, 6)
                tr["netPnlR"] = round(net_pnl_usd / risk_usd, 4) if risk_usd > 0 else 0.0
                tr["fundingPnlUsd"] = None
                tr["fundingStatus"] = "NOT_MODELED_NO_CONFIRMED_RATE_FEED"
                tr["closedAt"] = close_sec
                tr["closedAtIso"] = datetime.datetime.fromtimestamp(
                    close_sec, tz=datetime.timezone.utc
                ).isoformat() if close_sec else now_iso
                changed = True
                telegram_notifier.notify_trade_closed(tr)

        return changed


    @staticmethod
    def _apply_funding_events(trades: List[Dict[str, Any]], symbol: str,
                              funding_events: List[Dict[str, Any]]) -> bool:
        """Apply normalized timestamped funding events once per eligible trade.

        Required fields: eventId, time, rate (decimal fraction), markPrice.
        Positive rates mean longs pay and shorts receive.
        """
        changed = False
        for event in funding_events or []:
            try:
                event_id = str(event.get("eventId") or "").strip()
                event_symbol = str(event.get("symbol") or symbol).strip().upper()
                settled_at = TradeLogger._to_sec(event.get("time"))
                rate = float(event.get("rate"))
                mark_price = float(event.get("markPrice"))
                if (not event_id or event_symbol != symbol or settled_at <= 0
                        or not __import__("math").isfinite(rate)
                        or not __import__("math").isfinite(mark_price) or mark_price <= 0):
                    continue
            except (TypeError, ValueError):
                continue
            for trade in trades:
                if trade.get("symbol") != symbol:
                    continue
                opened_at = TradeLogger._to_sec(trade.get("openedAt"))
                closed_at = TradeLogger._to_sec(trade.get("closedAt")) if trade.get("closedAt") else 0
                if opened_at <= 0 or settled_at < opened_at or (closed_at and settled_at >= closed_at):
                    continue
                applied = trade.setdefault("fundingEventIds", [])
                if event_id in applied:
                    continue
                quantity = float(trade.get("paperQuantity", 0.0))
                tp1_at = TradeLogger._to_sec(trade.get("tp1HitAt"))
                fraction = 0.5 if tp1_at and settled_at >= tp1_at else 1.0
                notional = quantity * mark_price * fraction
                pnl = -notional * rate if trade.get("direction") == "LONG" else notional * rate
                trade["fundingPnlUsd"] = round(float(trade.get("fundingPnlUsd") or 0.0) + pnl, 8)
                applied.append(event_id)
                trade["fundingStatus"] = "MODELED_FROM_TIMESTAMPED_RATE_EVENTS"
                trade["fundingLastSettledAt"] = settled_at
                if trade.get("grossPnlUsd") is not None:
                    trade["netPnlUsd"] = round(float(trade["grossPnlUsd"]) -
                        float(trade.get("feesUsd", 0.0)) + trade["fundingPnlUsd"], 6)
                    risk_usd = abs(float(trade.get("entryPrice", 0)) -
                        float(trade.get("initialStopLoss", trade.get("stopLoss", 0)))) * quantity
                    if risk_usd > 0:
                        trade["netPnlR"] = round(trade["netPnlUsd"] / risk_usd, 4)
                changed = True
        return changed

    def process_analysis(
        self,
        symbol: str,
        current_tf: str,
        current_price: float,
        candles: List[Dict[str, Any]],
        execution_plan: Optional[Dict[str, Any]],
        kill_zone: str = "Off-Session",
        funding_events: Optional[List[Dict[str, Any]]] = None
    ) -> Dict[str, Any]:
        """Updates outcomes, applies funding settlements, and logs new setups."""
        with self._lock:
            trades = self._load()
            changed = self._update_open_trades(trades, symbol, candles, current_price)
            changed = self._apply_funding_events(trades, symbol, funding_events or []) or changed

            now_dt = datetime.datetime.now(datetime.timezone.utc)
            now_sec = int(now_dt.timestamp())
            today_str = now_dt.strftime("%Y-%m-%d")

            # 1. Active Open Trade Check (Single global active trade across all timeframes per symbol)
            open_active = next(
                (t for t in reversed(trades)
                 if t.get("status") == "OPEN"
                 and t.get("symbol") == symbol),
                None
            )

            # 2. Hard Daily Limit Check: Max 2 trades per day per symbol
            today_trades = [
                t for t in trades
                if t.get("symbol") == symbol
                and (str(t.get("openedAtIso", "")).startswith(today_str) or str(t.get("closedAtIso", "")).startswith(today_str))
            ]
            daily_limit_reached = len(today_trades) >= 2

            # 3. Post-Trade Cooldown: 20 minutes to prevent revenge trading or immediate whipsaw flips
            last_closed = next(
                (t for t in reversed(trades)
                 if t.get("symbol") == symbol and t.get("closedAt")),
                None
            )
            in_cooldown = False
            cooldown_rem_mins = 0
            if last_closed:
                closed_sec = int(last_closed.get("closedAt", 0))
                elapsed = now_sec - closed_sec
                if closed_sec > 0 and elapsed < 1200:
                    in_cooldown = True
                    cooldown_rem_mins = max(1, int((1200 - elapsed) / 60))

            can_open = (not open_active) and (not daily_limit_reached) and (not in_cooldown)

            if can_open and execution_plan and str(execution_plan.get("status", "")).startswith("TRIGGERED"):
                direction = str(execution_plan.get("setupType", "LONG")).upper()
                entry = float(execution_plan.get("entryPrice", 0))
                sl = float(execution_plan.get("stopLoss", 0))
                tp = float(execution_plan.get("takeProfit", 0))
                trig_time = self._to_sec(
                    execution_plan.get("triggerTime") or execution_plan.get("timestamp") or 0
                )
                opened_at = self._to_sec(execution_plan.get("timestamp") or now_sec) or now_sec
                rr_num = self._parse_rr(execution_plan.get("riskReward"), entry, sl, tp)
                valid_levels = (
                    direction == "LONG" and sl < entry < tp
                ) or (
                    direction == "SHORT" and tp < entry < sl
                )

                if direction in {"LONG", "SHORT"} and valid_levels and rr_num >= 2.0:
                    sig_key = f"{symbol}|{current_tf}|{direction}|{trig_time}|{round(sl, 2)}"
                    already_logged = any(t.get("sigKey") == sig_key for t in trades)

                    if not already_logged:
                        new_trade = {
                            "id": f"TRD-{uuid.uuid4().hex[:8].upper()}",
                            "sigKey": sig_key,
                            "symbol": symbol,
                            "timeframe": current_tf,
                            "direction": direction,
                            "status": "OPEN",
                            "entryPrice": round(entry, 4),
                            "stopLoss": round(sl, 4),
                            "initialStopLoss": round(sl, 4),
                            "takeProfit": round(tp, 4),
                            "riskReward": rr_num,
                            "htfZone": str(execution_plan.get("htfZone", "HTF POI")),
                            "ltfTrigger": str(execution_plan.get("ltfTrigger", f"{current_tf} CHoCH")),
                            "killZone": kill_zone,
                            "rationale": str(execution_plan.get("rationale", "")),
                            "triggerTime": trig_time,
                            "openedAt": opened_at,
                            "openedAtIso": now_dt.isoformat(),
                            "closedAt": None,
                            "closedAtIso": None,
                            "exitPrice": None,
                            "pnlR": 0.0,
                            "paperQuantity": self._paper_cost_config()["notional_usd"] / entry,
                            "fundingPnlUsd": 0.0,
                            "fundingStatus": "AWAITING_VERIFIED_RATE_EVENTS",
                            "fundingEventIds": []
                        }
                        trades.append(new_trade)
                        open_active = new_trade
                        changed = True
                        telegram_notifier.notify_trade_opened(new_trade)

            if changed:
                self._save(trades)

            summary = self._build_summary(trades)
            summary["activeTrade"] = open_active
            summary["dailyLimitReached"] = daily_limit_reached
            summary["inCooldown"] = in_cooldown
            summary["cooldownRemainingMins"] = cooldown_rem_mins
            summary["todayTradesCount"] = len(today_trades)
            return summary

    def get_summary(self) -> Dict[str, Any]:
        with self._lock:
            return self._build_summary(self._load())

    def clear(self) -> Dict[str, Any]:
        with self._lock:
            self._save([])
            return self._build_summary([])

    @staticmethod
    def _build_summary(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
        wins = sum(1 for t in trades if t.get("status") == "TP_HIT")
        partials = sum(1 for t in trades if t.get("status") == "PARTIAL_TP1_BE")
        losses = sum(1 for t in trades if t.get("status") == "SL_HIT")
        open_count = sum(1 for t in trades if t.get("status") == "OPEN")
        closed = wins + partials + losses
        # A TP1-then-breakeven trade is a realized positive partial outcome.
        win_rate = round(((wins + partials) / closed) * 100.0, 1) if closed > 0 else 0.0
        closed_trades = [t for t in trades if t.get("status") in ("TP_HIT", "SL_HIT", "PARTIAL_TP1_BE")]
        gross_r = round(sum(float(t.get("grossPnlR", t.get("pnlR", 0.0))) for t in closed_trades), 2)
        net_r = round(sum(float(t.get("netPnlR", t.get("pnlR", 0.0))) for t in closed_trades), 2)
        fees_usd = round(sum(float(t.get("feesUsd", 0.0)) for t in closed_trades), 4)
        net_usd = round(sum(float(t.get("netPnlUsd", 0.0)) for t in closed_trades), 4)

        return {
            "stats": {
                "total": len(trades),
                "open": open_count,
                "wins": wins + partials,
                "fullWins": wins,
                "partialWins": partials,
                "losses": losses,
                "winRate": win_rate,
                "netR": net_r,
                "grossR": gross_r,
                "feesUsd": fees_usd,
                "netPnlUsd": net_usd,
                "fundingModeled": any(t.get("fundingStatus") == "MODELED_FROM_TIMESTAMPED_RATE_EVENTS" for t in trades),
                "fundingPnlUsd": round(sum(float(t.get("fundingPnlUsd") or 0.0) for t in closed_trades), 4),
                "netRLabel": "Net after estimated trading fees and recorded funding events; unobserved funding excluded"
            },
            "trades": list(reversed(trades[-100:]))
        }

