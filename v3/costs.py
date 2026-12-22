"""Fee estimates for explicitly verified linear, quote-settled contracts only."""
from decimal import Decimal

def estimate_linear_cost(*, entry, exit, point_value, taker_rate, slippage_points=0):
    """Return round-trip cost per contract in quote currency and price points.
    Caller must verify linear payoff and matching quote/settlement currency.
    Funding, taxes and additional charges are not included.
    """
    entry,exit,point_value,rate,slippage=map(lambda x:Decimal(str(x)),
        (entry,exit,point_value,taker_rate,slippage_points))
    if not all(x.is_finite() for x in (entry,exit,point_value,rate,slippage)):
        raise ValueError("nonfinite cost input")
    if min(entry,exit,point_value)<=0 or not 0<=rate<1 or slippage<0:
        raise ValueError("invalid cost input")
    fees=(entry+exit)*point_value*rate
    total=fees+slippage*point_value
    return {"fee_per_contract":str(fees),"cost_per_unit":str(total),
            "cost_points":str(total/point_value),
            "funding_included":False,"taxes_included":False}

def maximum_stop(target,cost_points):
    target,cost=map(lambda x:Decimal(str(x)),(target,cost_points))
    if not target.is_finite() or not cost.is_finite() or cost<0 or target<=3*cost:
        raise ValueError("no positive compatible stop")
    return (target-3*cost)/2
