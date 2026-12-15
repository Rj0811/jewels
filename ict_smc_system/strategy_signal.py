"""Shared, strategy-neutral signal contract for Jewels Pro paper strategies.

This model is deliberately an adapter layer: existing strategy rules and legacy
API payloads remain unchanged while engines converge on one typed interface.
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class StrategySignal:
    strategy: str
    direction: str
    status: str
    context_timeframe: Optional[str] = None
    setup_timeframe: Optional[str] = None
    execution_timeframe: Optional[str] = None
    entry_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    risk_reward: Optional[float] = None
    trigger_time: Optional[int] = None
    timestamp: Optional[int] = None
    rationale: str = ""
    confluences: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_execution_plan(
        cls,
        plan: Optional[Dict[str, Any]],
        strategy: str = "reversal",
    ) -> Optional["StrategySignal"]:
        """Adapt the existing dashboard execution-plan dictionary."""
        if not plan:
            return None

        direction = str(plan.get("setupType", "")).upper()
        if direction not in ("LONG", "SHORT"):
            return None

        def optional_float(value: Any) -> Optional[float]:
            if value is None or isinstance(value, bool):
                return None
            try:
                return float(value)
            except (TypeError, ValueError):
                return None

        rr_value = plan.get("riskReward")
        if isinstance(rr_value, str):
            rr_value = rr_value.strip().upper().removesuffix("R").strip()
        def optional_int(value: Any) -> Optional[int]:
            parsed = optional_float(value)
            return int(parsed) if parsed is not None else None

        return cls(
            strategy=strategy,
            direction=direction,
            status=str(plan.get("status", "UNKNOWN")),
            context_timeframe=plan.get("contextTimeframe"),
            setup_timeframe=plan.get("setupTimeframe"),
            execution_timeframe=plan.get("executionTimeframe") or plan.get("tf"),
            entry_price=optional_float(plan.get("entryPrice")),
            stop_loss=optional_float(plan.get("stopLoss")),
            take_profit=optional_float(plan.get("takeProfit")),
            risk_reward=optional_float(rr_value),
            trigger_time=optional_int(plan.get("triggerTime")),
            timestamp=optional_int(plan.get("timestamp")),
            rationale=str(plan.get("rationale", "")),
            confluences=list(plan.get("confluences") or []),
            metadata={
                key: value for key, value in plan.items()
                if key not in {
                    "setupType", "status", "contextTimeframe", "setupTimeframe",
                    "executionTimeframe", "tf", "entryPrice", "stopLoss",
                    "takeProfit", "riskReward", "triggerTime", "timestamp",
                    "rationale", "confluences",
                }
            },
        )

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-friendly, strategy-neutral representation."""
        return {
            "strategy": self.strategy,
            "direction": self.direction,
            "status": self.status,
            "contextTimeframe": self.context_timeframe,
            "setupTimeframe": self.setup_timeframe,
            "executionTimeframe": self.execution_timeframe,
            "entryPrice": self.entry_price,
            "stopLoss": self.stop_loss,
            "takeProfit": self.take_profit,
            "riskReward": self.risk_reward,
            "triggerTime": self.trigger_time,
            "timestamp": self.timestamp,
            "rationale": self.rationale,
            "confluences": list(self.confluences),
            "metadata": dict(self.metadata),
        }
