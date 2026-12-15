"""Shared opportunity aggregation and conservative paper-risk gate.

No exchange execution is performed here. Signals are ranked independently and
only a single non-conflicting paper candidate is admitted per symbol.
"""
from typing import Any, Dict, Iterable, List, Optional

from .strategy_signal import StrategySignal


class OpportunityRiskManager:
    def __init__(self, min_rr: float = 2.0, max_open_positions: int = 1,
                 max_trades_per_day: Optional[int] = None, cooldown_seconds: int = 1200):
        self.min_rr = float(min_rr)
        self.max_open_positions = int(max_open_positions)
        self.max_trades_per_day = int(max_trades_per_day) if max_trades_per_day is not None else None
        self.cooldown_seconds = int(cooldown_seconds)

    @staticmethod
    def _valid(signal: StrategySignal) -> bool:
        e, s, t = signal.entry_price, signal.stop_loss, signal.take_profit
        if e is None or s is None or t is None or e <= 0:
            return False
        if signal.direction == "LONG":
            return s < e < t
        if signal.direction == "SHORT":
            return t < e < s
        return False

    def aggregate(self, signals: Iterable[StrategySignal]) -> List[Dict[str, Any]]:
        """Return all valid independent candidates, de-duplicated by strategy/setup."""
        ranked = []
        seen = set()
        priority = {"reversal": 0, "continuation": 1, "scalping": 2}
        for signal in signals:
            if not signal.status.startswith("TRIGGERED") or not self._valid(signal):
                continue
            min_required_rr = 1.5 if signal.strategy == "scalping" else (1.8 if signal.status in ("TRIGGERED_MSNR", "TRIGGERED_PO3_REVERSAL", "TRIGGERED_CONTINUATION") else self.min_rr)
            if signal.risk_reward is None or signal.risk_reward < min_required_rr:
                continue
            key = (signal.strategy, signal.direction, signal.trigger_time,
                   signal.execution_timeframe, signal.entry_price, signal.stop_loss)
            if key in seen:
                continue
            seen.add(key)
            item = signal.to_dict()
            item["riskApproved"] = False
            ranked.append(item)
        ranked.sort(key=lambda x: (priority.get(x["strategy"], 99),
                                   -(x.get("riskReward") or 0),
                                   -(x.get("timestamp") or 0)))
        return ranked

    def select_paper_candidate(self, candidates: List[Dict[str, Any]],
                               open_positions: int = 0,
                               trades_today: int = 0,
                               in_cooldown: bool = False,
                               open_directions: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
        if open_positions >= self.max_open_positions:
            return None
        if (self.max_trades_per_day is not None and self.max_trades_per_day > 0 and trades_today >= self.max_trades_per_day) or in_cooldown:
            return None
        blocked_dirs = {str(d).upper() for d in (open_directions or []) if d}
        for candidate in candidates:
            if str(candidate.get("direction", "")).upper() in blocked_dirs:
                continue
            approved = dict(candidate)
            approved["riskApproved"] = True
            return approved
        return None
