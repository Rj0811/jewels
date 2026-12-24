"""Offline-only managed paper exits. Initial entry/risk approval is unchanged."""
from dataclasses import dataclass, asdict
from structure import structure
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING
import hashlib
import json
import math
from statistics import mean
from paper import Paper
from fills import simulate_fill
from costs import estimate_linear_cost

def numeric(v):
    return type(v) in (int,float) and math.isfinite(v)

@dataclass(frozen=True)
class ExitPolicy:
    # Zero disables the respective feature. All distances are in original risk units.
    partial_at_r: float=0
    partial_fraction: float=0
    break_even_at_r: float=0
    trail_at_r: float=0
    trail_distance_r: float=0
    volatility_window: int=0
    volatility_multiple: float=0
    swing_window: int=0
    confirmed_swing_at_r: float=0
    swing_buffer_ticks: int=0

    def __post_init__(self):
        vals=asdict(self)
        if any(not numeric(v) or v<0 for v in vals.values()):
            raise ValueError("exit policy settings must be finite and nonnegative")
        if (bool(self.partial_at_r)!=bool(self.partial_fraction) or self.partial_fraction>=1
                or bool(self.trail_at_r)!=bool(self.trail_distance_r)
                or self.break_even_at_r>10 or self.partial_at_r>10 or self.trail_at_r>10
                or self.trail_distance_r>10 or self.volatility_multiple>100
                or self.confirmed_swing_at_r>10 or type(self.swing_buffer_ticks)!=int
                or self.swing_buffer_ticks>100 or (self.swing_buffer_ticks and not self.confirmed_swing_at_r)
                or type(self.volatility_window)!=int or type(self.swing_window)!=int
                or self.volatility_window not in (0,*range(2,101))
                or self.swing_window not in (0,*range(2,101))
                or bool(self.volatility_window)!=bool(self.volatility_multiple)
                or (self.volatility_window or self.swing_window) and not self.trail_at_r):
            raise ValueError("incompatible exit policy settings")

    def fingerprint(self,tick):
        data=asdict(self)
        if not self.confirmed_swing_at_r:
            data.pop("confirmed_swing_at_r");data.pop("swing_buffer_ticks")
        return hashlib.sha256(json.dumps(dict(policy=data,tick=float(tick)),sort_keys=True,
                                         allow_nan=False).encode()).hexdigest()

def parse_policy(data):
    if not isinstance(data,dict):
        raise ValueError("exit policy must be an object")
    try:
        return ExitPolicy(**data)
    except TypeError as exc:
        raise ValueError("unknown exit policy settings") from exc

REGIMES=("bullish_trend","bearish_trend","balanced","choppy","transition","unknown")

@dataclass(frozen=True)
class RegimePolicy:
    default: ExitPolicy
    overrides: tuple

    def __post_init__(self):
        if not isinstance(self.default,ExitPolicy) or not self.overrides or any(k not in REGIMES or not isinstance(v,ExitPolicy) for k,v in self.overrides) or len({k for k,v in self.overrides})!=len(self.overrides):
            raise ValueError("invalid regime exit mapping")

    def for_regime(self,regime):
        return dict(self.overrides).get(regime,self.default)

    def fingerprint(self,tick):
        data=dict(default=self.default.fingerprint(tick),overrides={k:v.fingerprint(tick) for k,v in self.overrides})
        return hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()

def parse_experiment(data):
    if not isinstance(data,dict):
        raise ValueError("exit policy must be an object")
    if "default" not in data and "overrides" not in data:
        return parse_policy(data)
    if set(data)!={"default","overrides"} or not isinstance(data["overrides"],dict):
        raise ValueError("invalid regime exit policy schema")
    return RegimePolicy(parse_policy(data["default"]),tuple(sorted((k,parse_policy(v)) for k,v in data["overrides"].items())))

def experiment_dict(policy):
    if isinstance(policy,RegimePolicy):
        return dict(default=asdict(policy.default),overrides={k:asdict(v) for k,v in policy.overrides})
    return asdict(policy)

def confirmed_swing(bars,now,side,tick,buffer_ticks):
    """Only currently active, causally confirmed swings from contiguous closed 1m bars."""
    closed=[b for b in bars if b.ts+60<=now][-60:]
    if not closed or now-(closed[-1].ts+60)>=60:
        return None
    suffix=[closed[-1]]
    for b in reversed(closed[:-1]):
        if suffix[-1].ts-b.ts!=60:
            break
        suffix.append(b)
    result=structure(list(reversed(suffix)),now)
    level_side="low" if side=="BUY" else "high"
    level=result.get("active_levels",{}).get(level_side)
    if level is None:
        return None
    swing=next(s for s in reversed(result["swings"]) if s["side"]==level_side and s["price"]==level)
    return dict(stop=level+(-1 if side=="BUY" else 1)*float(tick)*buffer_ticks,
                pivot_ts=swing["pivot_ts"],confirmed_ts=swing["confirmed_ts"])

class ManagedPaper(Paper):
    """Explicitly separate offline ledger; never selected by Runtime."""
    def __init__(self,journal,symbol,*,policy,tick,**kw):
        if not isinstance(policy,(ExitPolicy,RegimePolicy)) or not numeric(tick) or tick<=0:
            raise ValueError("invalid exit policy or tick")
        self.experiment=policy
        self.policy=policy.default if isinstance(policy,RegimePolicy) else policy
        self.entry_regime="unknown"
        self.closed_bars=()
        self._swing_cache=None
        self.tick=Decimal(str(tick))
        self.policy_id=policy.fingerprint(tick)
        super().__init__(journal,symbol,**kw)
        if any(p.get("management",{}).get("policy_id")!=self.policy_id for p in self.closed+([self.position] if self.position else [])):
            raise ValueError("managed experiment ledger differs from exit policy")
        if self.position and isinstance(policy,RegimePolicy):
            self.entry_regime=self.position["management"].get("entry_regime","unknown")
            self.policy=policy.for_regime(self.entry_regime)
            if self.position["management"].get("selected_policy_id")!=self.policy.fingerprint(tick):
                raise ValueError("recovered regime policy does not match experiment")

    def consider(self,candidate,quote,now,book=None):
        if book is None:
            return {"allowed":False,"reason":"managed experiment requires displayed depth"}
        if self.position is None and isinstance(self.experiment,RegimePolicy):
            regime=(candidate or {}).get("entry_regime","unknown")
            self.entry_regime=regime if regime in REGIMES else "unknown"
            self.policy=self.experiment.for_regime(self.entry_regime)
        return super().consider(candidate,quote,now,book=book)

    def _entry_extras(self,p):
        qty=Decimal(str(p["quantity"]))
        step=Decimal(str(self.spec["quantity_step"]))
        partial=(qty*Decimal(str(self.policy.partial_fraction))/step).to_integral_value(rounding=ROUND_FLOOR)*step
        minimum=Decimal(str(self.spec["min_quantity"]))
        if partial<minimum or qty-partial<minimum:
            partial=Decimal(0)
        extra=dict(entry_regime=self.entry_regime,selected_policy_id=self.policy.fingerprint(float(self.tick))) if isinstance(self.experiment,RegimePolicy) else {}
        return dict(initial_stop=p["stop"],management=dict(policy_id=self.policy_id,last_quote_ts=p["ts"],**extra,
            mfe_points=0.,mae_points=0.,samples=[],observations=0,partial_remaining=str(partial),
            partial_ready_ts=None,partial_trigger_ts=None,partial_status="waiting" if partial else "disabled_or_below_minimum"))

    def _save(self,p,m,stop,remaining,legs,last_fill_ts,ts,now):
        state=dict(candidate_id=p["candidate_id"],management=m,stop=stop,remaining=str(remaining),
                   exit_legs=legs,last_fill_ts=last_fill_ts)
        self.j.append(self.symbol,"paper_management",ts,state,observed_ts=now,source_id=f'{p["candidate_id"]}:{ts}')
        self.position=dict(p,**state)
        if m.get("terminal_reason"):
            self.position.update(pending_exit=m["terminal_reason"],exit_ready_ts=m["terminal_ready_ts"])

    def _ratchet(self,p,m,price,sign,now):
        policy=self.policy
        initial_r=abs(p["entry"]-p["initial_stop"])
        move=m["mfe_points"]/initial_r
        stop=p["stop"]
        choices=[stop]
        if policy.break_even_at_r and move>=policy.break_even_at_r:
            choices.append(p["entry"])
        if policy.trail_at_r and move>=policy.trail_at_r:
            distance=policy.trail_distance_r*initial_r
            samples=m["samples"]
            if policy.volatility_window and len(samples)>=policy.volatility_window:
                w=samples[-policy.volatility_window:]
                distance=max(distance,policy.volatility_multiple*mean(abs(b-a) for a,b in zip(w,w[1:])))
            choices.append(p["entry"]+sign*(m["mfe_points"]-distance))
            if policy.swing_window and len(samples)>=policy.swing_window:
                w=samples[-policy.swing_window:]
                # Past executable-side extrema only, not confirmed candle pivots.
                choices.append(min(w) if sign==1 else max(w))
        if policy.confirmed_swing_at_r and move>=policy.confirmed_swing_at_r:
            b=self.closed_bars
            if b and 0<=now-(b[-1].ts+60)<60:
                key=(tuple(b)[-60:],p["side"],policy.swing_buffer_ticks)
                if self._swing_cache is None or self._swing_cache[0]!=key:
                    self._swing_cache=(key,confirmed_swing(b,now,p["side"],self.tick,policy.swing_buffer_ticks))
                swing=self._swing_cache[1]
                if swing and swing["stop"]>0 and sign*(price-swing["stop"])>=float(self.tick) and sign*(swing["stop"]-stop)>0:
                    choices.append(swing["stop"])
                    m["confirmed_swing"]=swing
        raw=max(choices) if sign==1 else min(choices)
        # Never set a new stop through the current executable quote.
        raw=min(raw,price-float(self.tick)) if sign==1 else max(raw,price+float(self.tick))
        rounded=(Decimal(str(raw))/self.tick).to_integral_value(rounding=ROUND_FLOOR if sign==1 else ROUND_CEILING)*self.tick
        return max(stop,float(rounded)) if sign==1 else min(stop,float(rounded))

    def quote(self,quote,now,book=None):
        bid,ask,ts=(quote[k] for k in ("bid","ask","ts"))
        p=self.position
        if not p or book is None or not all(numeric(v) for v in (bid,ask,ts,now)) or not 0<bid<ask or not 0<=now-ts<=5:
            return None
        m=dict(p["management"])
        if ts<=max(m["last_quote_ts"],p.get("last_fill_ts",0)):
            return None
        sign=1 if p["side"]=="BUY" else -1
        price=bid if sign==1 else ask
        excursion=sign*(price-p["entry"])
        max_window=max(2,self.policy.volatility_window,self.policy.swing_window)
        m.update(last_quote_ts=ts,observations=m["observations"]+1,
                 mfe_points=max(m["mfe_points"],excursion),mae_points=max(m["mae_points"],-excursion),
                 samples=(m["samples"]+[price])[-max_window:])
        remaining=Decimal(str(p.get("remaining",p["quantity"])))
        legs=list(p.get("exit_legs",[]))
        last_fill=p.get("last_fill_ts",0)
        r=abs(p["entry"]-p["initial_stop"])
        # Existing stop/final target/timeout take priority over a scale-out.
        terminal=(p.get("pending_exit") or ("stop" if sign*(price-p["stop"])<=0 else
                  "target" if sign*(price-p["target"])>=0 else "timeout" if now-p["ts"]>=3600 else None))
        if terminal:
            if not m.get("terminal_reason"):
                m.update(terminal_reason=terminal,terminal_ready_ts=now+self.exit_latency_seconds)
            if m["partial_status"] in ("waiting","pending"):
                m["partial_status"]="cancelled_by_terminal"
            self._save(p,m,p["stop"],remaining,legs,last_fill,ts,now)
            return super().quote(quote,now,book=book)
        if m["partial_status"]=="waiting" and excursion>=self.policy.partial_at_r*r:
            m.update(partial_status="pending",partial_trigger_ts=ts,partial_ready_ts=now+self.exit_latency_seconds)
        elif m["partial_status"]=="pending" and ts>=m["partial_ready_ts"] and ts>m["partial_trigger_ts"]:
            requested=Decimal(m["partial_remaining"])
            fill=simulate_fill("SELL" if sign==1 else "BUY",requested,book["buy"],book["sell"])
            filled=Decimal(fill["filled"])
            if filled>0:
                actual=float(fill["average_price"])
                cost=p["cost_per_unit"]
                if p.get("linear_fee_rate") is not None:
                    cost=float(estimate_linear_cost(entry=p["entry"],exit=actual,point_value=p["point_value"],
                        taker_rate=p["linear_fee_rate"],slippage_points=p["slippage_points"])["cost_per_unit"])
                legs.append(dict(quantity=str(filled),price=actual,cost_per_unit=cost,ts=now,fill=fill,reason="scale_out"))
                remaining-=filled
                requested-=filled
                last_fill=ts
                m.update(partial_remaining=str(requested),partial_status="filled" if not requested else "pending")
        stop=self._ratchet(p,m,price,sign,now)
        self._save(p,m,stop,remaining,legs,last_fill,ts,now)
        return None
