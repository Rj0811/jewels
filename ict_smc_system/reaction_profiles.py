from dataclasses import dataclass, replace

@dataclass(frozen=True)
class ReactionProfile:
    allow_tested: bool = False
    reaction_bars: int = 1
    stop_bars: int = 6
    min_rr: float = 1.8
    max_rr: float = 3.5
    target_mode: str = "nearest"

STRICT = ReactionProfile()
PROFILES = {
    "strict": STRICT,
    "tested": replace(STRICT, allow_tested=True),
    "multi_candle": replace(STRICT, reaction_bars=3),
    "local_stop": replace(STRICT, stop_bars=3),
    "lower_rr": replace(STRICT, min_rr=1.5),
    "liquidity_target": replace(STRICT, target_mode="liquidity_only"),
}
