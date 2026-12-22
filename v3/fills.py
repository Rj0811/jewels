"""Snapshot-only market fill simulation; no exchange orders."""
from decimal import Decimal
def simulate_fill(side, quantity, bids, asks):
    if side not in ("BUY","SELL"):
        raise ValueError("invalid side")
    qty=Decimal(str(quantity))
    if not qty.is_finite() or qty<=0:
        raise ValueError("invalid quantity")
    def levels(rows):
        out={}
        for row in rows:
            p,q=Decimal(str(row["price"])),Decimal(str(row["size"]))
            if not p.is_finite() or not q.is_finite() or p<=0 or q<0 or p in out:
                raise ValueError("invalid depth")
            out[p]=q
        return {p:q for p,q in out.items() if q>0}
    b,a=levels(bids),levels(asks)
    if not b or not a or max(b)>=min(a):
        raise ValueError("empty or crossed book")
    book=a if side=="BUY" else b
    prices=sorted(book,reverse=side=="SELL")
    remaining=qty
    notional=Decimal(0)
    fills=[]
    for price in prices:
        take=min(remaining,book[price])
        if take:
            fills.append({"price":str(price),"quantity":str(take)})
            notional+=take*price
            remaining-=take
        if not remaining:
            break
    filled=qty-remaining
    average=notional/filled if filled else None
    slip=abs(average-prices[0]) if average is not None else None
    return {"complete":remaining==0,"requested":str(qty),"filled":str(filled),
            "unfilled":str(remaining),"average_price":str(average) if average is not None else None,
            "slippage_points":str(slip) if slip is not None else None,"fills":fills,
            "model":"displayed_snapshot_only"}
