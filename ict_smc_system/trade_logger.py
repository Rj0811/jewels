"""
Persistent Trade Logger for JEWELS Execution Model.
Logs triggered setups, deduplicates repeat analysis cycles, and tracks
live TP / SL outcomes against incoming market candles.
"""

import os
import json
import uuid
import datetime
import math
import threading
from typing import Dict, List, Any, Optional

from .telegram_bot import telegram_notifier
from .opportunity_manager import OpportunityRiskManager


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

    TP1_R_TARGET = 1.0
    TP1_POSITION_FRACTION = 0.5
    TRAIL_TRIGGER_R = 1.5
    TRAIL_LOCK_R = 1.0

    def __init__(
        self,
        log_file: str,
        shadow_log_file: Optional[str] = None,
        tp1_r_target: float = TP1_R_TARGET,
        trail_trigger_r: float = TRAIL_TRIGGER_R,
        trail_lock_r: float = TRAIL_LOCK_R,
    ):
        self.log_file = log_file
        self.tp1_r_target = float(tp1_r_target)
        self.trail_trigger_r = float(trail_trigger_r)
        self.trail_lock_r = float(trail_lock_r)
        if shadow_log_file is None:
            parent = os.path.dirname(log_file)
            self.shadow_log_file = os.path.join(parent, "strategy_trades.json") if parent else "strategy_trades.json"
        else:
            self.shadow_log_file = shadow_log_file
        self._lock = threading.Lock()
        self._ensure_dir()

    def _ensure_dir(self):
        parent = os.path.dirname(self.log_file)
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)

    def _load(self, path: Optional[str] = None) -> List[Dict[str, Any]]:
        target = path or self.log_file
        if not target or not os.path.exists(target):
            return []
        try:
            with open(target, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save(self, trades: List[Dict[str, Any]], path: Optional[str] = None, max_items: int = 500):
        target = path or self.log_file
        if not target:
            return
        self._ensure_dir()
        tmp_path = f"{target}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(trades[-max_items:], f, indent=2)
        os.replace(tmp_path, target)

    @staticmethod
    def _resolve_strategy_tag(
        strategy: Any = None,
        playbook: Any = None,
        status: Any = None,
    ) -> str:
        pb = str(playbook or "").strip().upper()
        if pb and pb != "NONE":
            return pb
        st = str(status or "").strip().upper()
        if st == "TRIGGERED_MSNR":
            return "MSNR_QML_REACTION"
        if st == "TRIGGERED_PO3_REVERSAL":
            return "PO3_REVERSAL"
        if st == "TRIGGERED_CONTINUATION":
            return "CONTINUATION"
        if st == "TRIGGERED_SCALP":
            return "SCALPING"
        strat = str(strategy or "").strip().lower()
        if strat == "continuation":
            return "CONTINUATION"
        if strat == "scalping":
            return "SCALPING"
        return "ICT_REVERSAL"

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

    @staticmethod
    def _paper_quantity(entry: float) -> float:
        """Convert the local paper notional into quantity with a safe default."""
        try:
            notional = float(os.environ.get("JEWELS_PAPER_NOTIONAL_USD", "1000"))
        except (TypeError, ValueError):
            notional = 1000.0
        if not math.isfinite(notional) or notional <= 0 or entry <= 0:
            notional = 1000.0
        return notional / entry if entry > 0 else 0.0

    def _update_open_trades(
        self,
        trades: List[Dict[str, Any]],
        symbol: str,
        candles: List[Dict[str, Any]],
        current_price: float,
        notify: bool = True,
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
            initial_sl = float(tr.get("initialStopLoss") or sl)
            tp = float(tr.get("takeProfit", 0))
            direction = tr.get("direction", "LONG")
            opened_sec = int(tr.get("openedAt", 0))
            rr_num = float(tr.get("riskReward", 0))

            if entry <= 0 or sl <= 0 or tp <= 0:
                continue

            tp1_hit = bool(tr.get("tp1Hit", False))
            tp1_hit_at = int(tr.get("tp1HitAt") or 0)
            trail_locked = bool(tr.get("trailLocked", False))
            trail_locked_at = int(tr.get("trailLockedAt") or 0)
            tp1_r = float(tr.get("tp1RTarget", self.tp1_r_target))
            trail_trig_r = float(tr.get("trailTriggerR", self.trail_trigger_r))
            trail_lock_r = float(tr.get("trailLockR", self.trail_lock_r))

            # Skip candles at/before the latest protective milestone so prior price
            # fluctuations cannot prematurely trigger CTC or trailed stop levels.
            min_eval_sec = max(
                opened_sec,
                tp1_hit_at if (tp1_hit and tp1_hit_at > 0) else 0,
                trail_locked_at if (trail_locked and trail_locked_at > 0) else 0,
            )
            post_candles = [
                c for c in (candles or [])
                if self._to_sec(c.get("time")) > min_eval_sec
            ]

            outcome = None
            exit_p = None
            close_sec = now_sec

            init_risk = abs(entry - initial_sl)
            tp1_target = (entry + init_risk * tp1_r) if direction == "LONG" else (entry - init_risk * tp1_r)
            trail_trig_px = (entry + init_risk * trail_trig_r) if direction == "LONG" else (entry - init_risk * trail_trig_r)
            trail_lock_px = (entry + init_risk * trail_lock_r) if direction == "LONG" else (entry - init_risk * trail_lock_r)
            tp1_just_triggered = False
            trail_just_triggered = False

            for c in post_candles:
                h = float(c.get("high", current_price))
                l = float(c.get("low", current_price))
                ct = self._to_sec(c.get("time")) or now_sec

                if direction == "LONG":
                    active_sl = float(tr.get("stopLoss", sl))
                    # OHLC cannot reveal intrabar ordering: if stop and TP1/TP
                    # share a candle, conservatively assume the stop happened first.
                    if l <= active_sl:
                        outcome, exit_p, close_sec = "SL_HIT", active_sl, ct
                        break
                    if not tp1_hit and h >= tp1_target:
                        tp1_hit = True
                        tr["tp1Hit"] = True
                        tr["tp1HitAt"] = ct
                        tr["stopLoss"] = max(active_sl, entry)
                        tp1_just_triggered = True
                        changed = True
                    if trail_trig_r > tp1_r and tp1_hit and not trail_locked and h >= trail_trig_px:
                        trail_locked = True
                        tr["trailLocked"] = True
                        tr["trailLockedAt"] = ct
                        tr["stopLoss"] = max(float(tr.get("stopLoss", entry)), trail_lock_px)
                        trail_just_triggered = True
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
                        tr["stopLoss"] = min(active_sl, entry)
                        tp1_just_triggered = True
                        changed = True
                    if trail_trig_r > tp1_r and tp1_hit and not trail_locked and l <= trail_trig_px:
                        trail_locked = True
                        tr["trailLocked"] = True
                        tr["trailLockedAt"] = ct
                        tr["stopLoss"] = min(float(tr.get("stopLoss", entry)), trail_lock_px)
                        trail_just_triggered = True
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

            if not outcome and notify:
                if trail_just_triggered:
                    if hasattr(telegram_notifier, "notify_trail_locked"):
                        telegram_notifier.notify_trail_locked(tr, trail_trig_px, float(tr.get("stopLoss", trail_lock_px)))
                    else:
                        telegram_notifier.notify_tp1_secured(tr, tp1_target)
                elif tp1_just_triggered:
                    telegram_notifier.notify_tp1_secured(tr, tp1_target)

            if outcome:
                if outcome == "SL_HIT" and tp1_hit:
                    tr["status"] = "PARTIAL_TP1_TRAIL" if trail_locked else "PARTIAL_TP1_BE"
                else:
                    tr["status"] = outcome
                tr["exitPrice"] = round(float(exit_p), 4)

                # Gross R blends the 50% TP1 scale-out (+tp1_r) with the runner exit (CTC, trailed SL, or full TP).
                if tp1_hit and init_risk > 0:
                    half = self.TP1_POSITION_FRACTION
                    if outcome == "TP_HIT":
                        rem_r = abs(rr_num)
                    else:
                        rem_r = ((float(exit_p) - entry) / init_risk) if direction == "LONG" else ((entry - float(exit_p)) / init_risk)
                    gross_r = half * tp1_r + (1.0 - half) * rem_r
                else:
                    gross_r = -1.0 if outcome == "SL_HIT" else abs(rr_num)

                qty = float(tr.get("paperQuantity", 0.0))
                risk_usd = abs(entry - initial_sl) * qty
                gross_pnl_usd = gross_r * risk_usd
                tr["grossPnlR"] = round(gross_r, 4)
                tr["pnlR"] = round(gross_r, 4)
                tr["grossPnlUsd"] = round(gross_pnl_usd, 6)
                tr["closedAt"] = close_sec
                tr["closedAtIso"] = datetime.datetime.fromtimestamp(
                    close_sec, tz=datetime.timezone.utc
                ).isoformat() if close_sec else now_iso
                changed = True
                if notify:
                    telegram_notifier.notify_trade_closed(tr)

        return changed


    def process_analysis(
        self,
        symbol: str,
        current_tf: str,
        current_price: float,
        candles: List[Dict[str, Any]],
        execution_plan: Optional[Dict[str, Any]],
        kill_zone: str = "Off-Session",
        strategy_signals: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Updates gross trade outcomes and logs new setups."""
        with self._lock:
            trades = self._load()
            changed = self._update_open_trades(trades, symbol, candles, current_price)

            now_dt = datetime.datetime.now(datetime.timezone.utc)
            now_sec = int(now_dt.timestamp())
            today_str = now_dt.strftime("%Y-%m-%d")

            # 1. Active Open Trades Check (Up to 1 open LONG + 1 open SHORT by default per symbol)
            open_trades = [
                t for t in trades
                if t.get("status") == "OPEN"
                and t.get("symbol") == symbol
            ]
            open_active = open_trades[-1] if open_trades else None
            open_directions = sorted({
                str(t.get("direction", "")).upper()
                for t in open_trades
                if t.get("direction")
            })
            try:
                max_open_trades = int(os.environ.get("JEWELS_MAX_OPEN_TRADES", "2") or 2)
            except (TypeError, ValueError):
                max_open_trades = 2
            open_slots_full = max_open_trades > 0 and len(open_trades) >= max_open_trades

            # 2. Optional Daily Limit Check (0 / unset = unlimited for paper testing)
            today_trades = [
                t for t in trades
                if t.get("symbol") == symbol
                and (str(t.get("openedAtIso", "")).startswith(today_str) or str(t.get("closedAtIso", "")).startswith(today_str))
            ]
            try:
                max_daily_trades = int(os.environ.get("JEWELS_MAX_TRADES_PER_DAY", "0") or 0)
            except (TypeError, ValueError):
                max_daily_trades = 0
            daily_limit_reached = max_daily_trades > 0 and len(today_trades) >= max_daily_trades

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

            can_open = (not open_slots_full) and (not daily_limit_reached) and (not in_cooldown)

            # One shared exposure slot per direction across independent strategy engines.
            selected_strategy = "reversal"
            if strategy_signals is not None:
                priority = {"reversal": 0, "continuation": 1, "scalping": 2}
                valid_candidates = []
                for signal in strategy_signals:
                    if not str(signal.get("status", "")).startswith("TRIGGERED"):
                        continue
                    direction = str(signal.get("direction", "")).upper()
                    try:
                        entry = float(signal.get("entryPrice") or 0)
                        sl = float(signal.get("stopLoss") or 0)
                        tp = float(signal.get("takeProfit") or 0)
                        rr = self._parse_rr(signal.get("riskReward"), entry, sl, tp)
                    except (TypeError, ValueError):
                        continue
                    levels_valid = (
                        entry > 0 and direction == "LONG" and sl < entry < tp
                    ) or (
                        entry > 0 and direction == "SHORT" and tp < entry < sl
                    )
                    min_rr = 1.5 if str(signal.get("strategy", "")) == "scalping" else 1.8
                    if levels_valid and rr >= min_rr:
                        candidate = dict(signal)
                        candidate["riskReward"] = rr
                        valid_candidates.append(candidate)
                valid_candidates.sort(
                    key=lambda item: (priority.get(str(item.get("strategy", "reversal")), 99),
                                      -float(item.get("riskReward") or 0))
                )
                approved = OpportunityRiskManager(
                    max_open_positions=max_open_trades,
                    max_trades_per_day=max_daily_trades,
                ).select_paper_candidate(
                    valid_candidates,
                    open_positions=len(open_trades),
                    trades_today=len(today_trades),
                    in_cooldown=in_cooldown,
                    open_directions=open_directions,
                )
                if approved:
                    selected = approved
                    selected_meta = selected.get("metadata") or {}
                    selected_strategy = str(selected.get("strategy", "reversal"))
                    selected_playbook = selected.get("playbook") or selected_meta.get("playbook")
                    execution_plan = {
                        "setupType": selected.get("direction"), "status": selected.get("status"),
                        "playbook": selected_playbook,
                        "strategy": selected_strategy,
                        "entryPrice": selected.get("entryPrice"), "stopLoss": selected.get("stopLoss"),
                        "takeProfit": selected.get("takeProfit"), "riskReward": selected.get("riskReward"),
                        "triggerTime": selected.get("triggerTime"), "timestamp": selected.get("timestamp"),
                        "contextTimeframe": selected.get("contextTimeframe"),
                        "setupTimeframe": selected.get("setupTimeframe"),
                        "executionTimeframe": selected.get("executionTimeframe"),
                        "tf": selected.get("executionTimeframe") or current_tf,
                        "htfZone": selected.get("htfZone") or selected_meta.get("htfZone") or "HTF POI",
                        "ltfTrigger": selected.get("ltfTrigger") or selected_meta.get("ltfTrigger") or "",
                        "rationale": selected.get("rationale", ""),
                        "confluences": selected.get("confluences", []),
                    }
                else:
                    execution_plan = None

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
                    entry > 0 and direction == "LONG" and sl < entry < tp
                ) or (
                    entry > 0 and direction == "SHORT" and tp < entry < sl
                )

                min_rr = 1.5 if selected_strategy == "scalping" else 1.8
                if (
                    direction in {"LONG", "SHORT"}
                    and direction not in open_directions
                    and valid_levels
                    and rr_num >= min_rr
                ):
                    sig_key = f"{symbol}|{current_tf}|{direction}|{trig_time}|{round(sl, 2)}"
                    already_logged = any(t.get("sigKey") == sig_key for t in trades)

                    if not already_logged:
                        plan_meta = execution_plan.get("metadata") or {}
                        playbook_name = execution_plan.get("playbook") or plan_meta.get("playbook")
                        strategy_tag = self._resolve_strategy_tag(
                            selected_strategy, playbook_name, execution_plan.get("status")
                        )
                        new_trade = {
                            "id": f"TRD-{uuid.uuid4().hex[:8].upper()}",
                            "sigKey": sig_key,
                            "symbol": symbol,
                            "strategy": selected_strategy,
                            "playbook": playbook_name,
                            "strategyTag": strategy_tag,
                            "timeframe": execution_plan.get("executionTimeframe") or current_tf,
                            "contextTimeframe": execution_plan.get("contextTimeframe"),
                            "setupTimeframe": execution_plan.get("setupTimeframe"),
                            "executionTimeframe": execution_plan.get("executionTimeframe") or current_tf,
                            "direction": direction,
                            "status": "OPEN",
                            "entryPrice": round(entry, 4),
                            "stopLoss": round(sl, 4),
                            "initialStopLoss": round(sl, 4),
                            "takeProfit": round(tp, 4),
                            "riskReward": rr_num,
                            "tp1RTarget": self.tp1_r_target,
                            "trailTriggerR": self.trail_trigger_r,
                            "trailLockR": self.trail_lock_r,
                            "htfZone": str(execution_plan.get("htfZone") or plan_meta.get("htfZone") or "HTF POI"),
                            "ltfTrigger": str(execution_plan.get("ltfTrigger") or plan_meta.get("ltfTrigger") or f"{current_tf} CHoCH"),
                            "killZone": kill_zone,
                            "rationale": str(execution_plan.get("rationale", "")),
                            "confluences": list(execution_plan.get("confluences") or []),
                            "triggerTime": trig_time,
                            "openedAt": opened_at,
                            "openedAtIso": now_dt.isoformat(),
                            "closedAt": None,
                            "closedAtIso": None,
                            "exitPrice": None,
                            "pnlR": 0.0,
                            "paperQuantity": self._paper_quantity(entry)
                        }
                        trades.append(new_trade)
                        open_trades.append(new_trade)
                        open_active = new_trade
                        changed = True
                        telegram_notifier.notify_trade_opened(new_trade)

            if changed:
                self._save(trades)

            # Shadow-track ALL triggered strategy engines independently (1 open per strategy+direction, no Telegram spam)
            shadow_trades = self._update_strategy_tracker(
                symbol=symbol,
                current_tf=current_tf,
                current_price=current_price,
                candles=candles,
                execution_plan=execution_plan,
                kill_zone=kill_zone,
                strategy_signals=strategy_signals,
                now_dt=now_dt,
            )

            summary = self._build_summary(trades, shadow_trades=shadow_trades)
            summary["activeTrade"] = open_active
            summary["activeTrades"] = open_trades
            summary["dailyLimitReached"] = daily_limit_reached
            summary["inCooldown"] = in_cooldown
            summary["cooldownRemainingMins"] = cooldown_rem_mins
            summary["todayTradesCount"] = len(today_trades)
            return summary

    def _update_strategy_tracker(
        self,
        symbol: str,
        current_tf: str,
        current_price: float,
        candles: List[Dict[str, Any]],
        execution_plan: Optional[Dict[str, Any]],
        kill_zone: str,
        strategy_signals: Optional[List[Dict[str, Any]]],
        now_dt: datetime.datetime,
    ) -> List[Dict[str, Any]]:
        """Independently track every triggered strategy signal for head-to-head comparison."""
        if not self.shadow_log_file:
            return []
        shadow_trades = self._load(self.shadow_log_file)
        shadow_changed = self._update_open_trades(
            shadow_trades, symbol, candles, current_price, notify=False
        )
        now_sec = int(now_dt.timestamp())

        raw_signals: List[Dict[str, Any]] = []
        if strategy_signals is not None:
            raw_signals = list(strategy_signals)
        elif execution_plan:
            raw_signals = [execution_plan]

        for sig in raw_signals:
            status = str(sig.get("status", ""))
            if not status.startswith("TRIGGERED"):
                continue
            meta = sig.get("metadata") or {}
            direction = str(sig.get("direction") or sig.get("setupType") or "").upper()
            if direction not in {"LONG", "SHORT"}:
                continue
            try:
                entry = float(sig.get("entryPrice") or 0)
                sl = float(sig.get("stopLoss") or 0)
                tp = float(sig.get("takeProfit") or 0)
                rr_num = self._parse_rr(sig.get("riskReward"), entry, sl, tp)
            except (TypeError, ValueError):
                continue

            valid_levels = (
                entry > 0 and direction == "LONG" and sl < entry < tp
            ) or (
                entry > 0 and direction == "SHORT" and tp < entry < sl
            )
            strat_name = str(sig.get("strategy") or meta.get("strategy") or "reversal")
            min_rr = 1.5 if strat_name == "scalping" else 1.8
            if not valid_levels or rr_num < min_rr:
                continue

            playbook_name = sig.get("playbook") or meta.get("playbook")
            strategy_tag = self._resolve_strategy_tag(strat_name, playbook_name, status)
            exec_tf = str(sig.get("executionTimeframe") or sig.get("tf") or current_tf)
            trig_time = self._to_sec(sig.get("triggerTime") or sig.get("timestamp") or 0)
            opened_at = self._to_sec(sig.get("timestamp") or now_sec) or now_sec

            has_open_same = any(
                t.get("status") == "OPEN"
                and t.get("symbol") == symbol
                and t.get("strategyTag") == strategy_tag
                and t.get("direction") == direction
                for t in shadow_trades
            )
            sig_key = f"{symbol}|{strategy_tag}|{exec_tf}|{direction}|{trig_time}|{round(sl, 2)}"
            already_logged = any(t.get("sigKey") == sig_key for t in shadow_trades)

            if has_open_same or already_logged:
                continue

            shadow_trades.append({
                "id": f"STR-{uuid.uuid4().hex[:8].upper()}",
                "sigKey": sig_key,
                "symbol": symbol,
                "strategy": strat_name,
                "playbook": playbook_name,
                "strategyTag": strategy_tag,
                "timeframe": exec_tf,
                "contextTimeframe": sig.get("contextTimeframe"),
                "setupTimeframe": sig.get("setupTimeframe"),
                "executionTimeframe": exec_tf,
                "direction": direction,
                "status": "OPEN",
                "entryPrice": round(entry, 4),
                "stopLoss": round(sl, 4),
                "initialStopLoss": round(sl, 4),
                "takeProfit": round(tp, 4),
                "riskReward": rr_num,
                "tp1RTarget": self.tp1_r_target,
                "trailTriggerR": self.trail_trigger_r,
                "trailLockR": self.trail_lock_r,
                "htfZone": str(sig.get("htfZone") or meta.get("htfZone") or "HTF POI"),
                "ltfTrigger": str(sig.get("ltfTrigger") or meta.get("ltfTrigger") or f"{exec_tf} CHoCH"),
                "killZone": kill_zone,
                "rationale": str(sig.get("rationale", "")),
                "confluences": list(sig.get("confluences") or []),
                "triggerTime": trig_time,
                "openedAt": opened_at,
                "openedAtIso": now_dt.isoformat(),
                "closedAt": None,
                "closedAtIso": None,
                "exitPrice": None,
                "pnlR": 0.0,
                "paperQuantity": self._paper_quantity(entry),
            })
            shadow_changed = True

        if shadow_changed:
            self._save(shadow_trades, path=self.shadow_log_file, max_items=2000)
        return shadow_trades

    def get_summary(self) -> Dict[str, Any]:
        with self._lock:
            shadow_trades = self._load(self.shadow_log_file) if self.shadow_log_file else []
            return self._build_summary(self._load(), shadow_trades=shadow_trades)

    def clear(self) -> Dict[str, Any]:
        with self._lock:
            self._save([])
            if self.shadow_log_file:
                self._save([], path=self.shadow_log_file, max_items=2000)
            return self._build_summary([], shadow_trades=[])

    @staticmethod
    def _aggregate_counts(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        wins = sum(1 for t in items if t.get("status") == "TP_HIT")
        partials = sum(1 for t in items if t.get("status") in ("PARTIAL_TP1_BE", "PARTIAL_TP1_TRAIL"))
        losses = sum(1 for t in items if t.get("status") == "SL_HIT")
        open_count = sum(1 for t in items if t.get("status") == "OPEN")
        closed = wins + partials + losses
        win_rate = round(((wins + partials) / closed) * 100.0, 1) if closed > 0 else 0.0
        closed_items = [t for t in items if t.get("status") in ("TP_HIT", "SL_HIT", "PARTIAL_TP1_BE", "PARTIAL_TP1_TRAIL")]
        gross_r = round(sum(float(t.get("grossPnlR", t.get("pnlR", 0.0))) for t in closed_items), 2)
        gross_usd = round(sum(float(t.get("grossPnlUsd", 0.0)) for t in closed_items), 4)
        return {
            "total": len(items),
            "open": open_count,
            "wins": wins + partials,
            "fullWins": wins,
            "partialWins": partials,
            "losses": losses,
            "winRate": win_rate,
            "grossR": gross_r,
            "grossPnlUsd": gross_usd,
        }

    @classmethod
    def _build_strategy_stats(cls, trades: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        buckets: Dict[str, List[Dict[str, Any]]] = {}
        for t in trades:
            tag = str(
                t.get("strategyTag")
                or cls._resolve_strategy_tag(t.get("strategy"), t.get("playbook"), None)
            )
            buckets.setdefault(tag, []).append(t)

        rows: List[Dict[str, Any]] = []
        for tag, items in buckets.items():
            rows.append({"strategy": tag, **cls._aggregate_counts(items)})

        rows.sort(key=lambda r: (r["grossR"], r["winRate"], r["total"]), reverse=True)
        return rows

    @classmethod
    def _build_summary(
        cls,
        trades: List[Dict[str, Any]],
        shadow_trades: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        shadow = shadow_trades or []

        return {
            "stats": {
                **cls._aggregate_counts(trades),
                "pnlLabel": "Gross simulated P&L; costs excluded"
            },
            "strategyStats": cls._build_strategy_stats(shadow),
            "executedStrategyStats": cls._build_strategy_stats(trades),
            "strategyTrades": list(reversed(shadow[-150:])),
            "trades": list(reversed(trades[-100:]))
        }

