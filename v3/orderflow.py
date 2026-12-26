"""Deterministic order-flow features; descriptive evidence, not trade signals."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
import math

def features(trades, now, tick_size, window=60, ratio=3, min_volume=5, *, bucket_ticks=1):
    if not all(math.isfinite(x) and x>0 for x in (tick_size,window,ratio,min_volume)) or ratio<=1:
        raise ValueError("invalid feature parameters")
    if type(bucket_ticks)!=int or not 1<=bucket_ticks<=100:
        raise ValueError("invalid footprint bucket")
    tick=Decimal(str(tick_size))
    bucket=tick*bucket_ticks
    rows=defaultdict(lambda: [0.0,0.0])
    selected=sorted((t for t in trades if now-window<=t.ts<=now),key=lambda t:t.ts)
    for t in selected:
        if t.side not in ("buy","sell") or not all(math.isfinite(x) and x>0 for x in (t.price,t.size)):
            raise ValueError("invalid trade")
        raw_idx=int((Decimal(str(t.price))/tick).to_integral_value(rounding=ROUND_HALF_UP))
        idx=raw_idx//bucket_ticks
        rows[idx][0 if t.side=="buy" else 1]+=t.size
    buy=sum(v[0] for v in rows.values())
    sell=sum(v[1] for v in rows.values())
    volume=buy+sell
    def imbalance(i,side):
        # Diagonal comparison between adjacent analytical buckets.
        other=i-1 if side==0 else i+1
        if other not in rows:
            return False
        a,b=rows[i][side],rows[other][1-side]
        return a>=min_volume and b>0 and a>=ratio*b
    def stacks(side):
        result=[]
        run=[]
        for i in sorted(rows):
            if imbalance(i,side):
                if run and i!=run[-1]+1:
                    if len(run)>=3: result.append(run)
                    run=[]
                run.append(i)
            else:
                if len(run)>=3: result.append(run)
                run=[]
        if len(run)>=3: result.append(run)
        return [[float(bucket*i) for i in r] for r in result]
    return {"count":len(selected),"volume":volume,"delta":buy-sell,
            "delta_fraction":(buy-sell)/volume if volume else None,
            "vwap":sum(t.price*t.size for t in selected)/volume if volume else None,
            "price_change":selected[-1].price-selected[0].price if selected else None,
            "poc":float(bucket*max(rows,key=lambda i:sum(rows[i]))) if rows else None,
            "buy_stacks":stacks(0),"sell_stacks":stacks(1),
            "levels":[{"price":float(bucket*i),"buy":rows[i][0],"sell":rows[i][1]} for i in sorted(rows)],
            "absorption":None,"confidence":None}
