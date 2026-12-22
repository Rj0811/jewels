"""Paper risk gate. All monetary inputs must use the same settlement currency."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR
import math

@dataclass(frozen=True)
class Limits:
    risk_fraction: float=.005
    daily_loss_fraction: float=.01
    max_trades: int=2
    max_consecutive_losses: int=2
    cooldown_seconds: float=300
    daily_profit_points: float=10
    max_spread: float=1

def assess(*, candidate, quote, now, equity, day_start_equity,
           realized_net, realized_points, trades_today, consecutive_losses,
           last_exit_ts, open_position, point_value, quantity_step,
           min_quantity, max_quantity, cost_per_unit, limits=Limits()):
    out={"allowed":False,"quantity":0,"reason":"invalid inputs","mode":"paper"}
    def deny(reason):
        return dict(out,reason=reason)
    try:
        positive=(equity,day_start_equity,point_value,quantity_step,min_quantity,max_quantity,
                  limits.risk_fraction,limits.daily_loss_fraction,limits.max_trades,
                  limits.max_consecutive_losses,limits.daily_profit_points,limits.max_spread)
        if not all(math.isfinite(x) and x>0 for x in positive):
            return out
        if not all(math.isfinite(x) for x in (now,realized_net,realized_points,cost_per_unit,limits.cooldown_seconds)) or cost_per_unit<0 or limits.cooldown_seconds<0 or not 0<limits.risk_fraction<=limits.daily_loss_fraction<=1:
            return out
        if not isinstance(trades_today,int) or not isinstance(consecutive_losses,int) or min(trades_today,consecutive_losses)<0 or max_quantity<min_quantity:
            return out
        if open_position:
            return deny("position already open")
        if trades_today>=limits.max_trades or consecutive_losses>=limits.max_consecutive_losses:
            return deny("trade or loss streak limit")
        if realized_points>=limits.daily_profit_points:
            return deny("daily points lock")
        if last_exit_ts is not None and (not math.isfinite(last_exit_ts) or now-last_exit_ts<limits.cooldown_seconds):
            return deny("cooldown")
        remaining=day_start_equity*limits.daily_loss_fraction+min(0,realized_net)
        if remaining<=0:
            return deny("daily loss limit")
        bid,ask,ts=(quote[k] for k in ("bid","ask","ts"))
        if not all(math.isfinite(x) for x in (bid,ask,ts)) or not 0<bid<=ask or not 0<=now-ts<=5 or ask-bid>limits.max_spread:
            return deny("invalid quote")
        if candidate["side"] not in ("BUY","SELL"):
            return out
        sign=1 if candidate["side"]=="BUY" else -1
        entry=ask if sign==1 else bid
        stop=sign*(entry-candidate["stop_reference"])
        target=sign*(candidate["target_reference"]-entry)
        if not all(math.isfinite(x) and x>0 for x in (stop,target)):
            return deny("invalid stop or target")
        unit_risk=stop*point_value+cost_per_unit
        if (target*point_value-cost_per_unit)/unit_risk<2:
            return deny("net reward risk below minimum")
        budget=min(equity*limits.risk_fraction,remaining)
        step=Decimal(str(quantity_step))
        qty=float((Decimal(str(min(budget/unit_risk,max_quantity)))/step).to_integral_value(rounding=ROUND_FLOOR)*step)
        if qty<min_quantity or qty*unit_risk>budget:
            return deny("quantity below minimum or risk budget exceeded")
        return dict(out,allowed=True,quantity=qty,reason="paper risk checks passed",
                    estimated_loss=qty*unit_risk,risk_budget=budget,entry_reference=entry)
    except (KeyError,TypeError,ValueError,ArithmeticError):
        return out
