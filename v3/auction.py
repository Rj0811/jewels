"""Trade-derived auction profile over an explicitly bounded interval."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
import math

def profile(trades, start, end, tick_size, value_fraction=.7):
    if not all(math.isfinite(x) for x in (start,end,tick_size,value_fraction)) or start>=end or tick_size<=0 or not 0<value_fraction<=1:
        raise ValueError("invalid profile parameters")
    tick=Decimal(str(tick_size))
    bins=defaultdict(float)
    volume=weighted=0.0
    for t in trades:
        if not start<=t.ts<end:
            continue
        if not all(math.isfinite(x) and x>0 for x in (t.price,t.size)):
            raise ValueError("invalid trade")
        i=int((Decimal(str(t.price))/tick).to_integral_value(rounding=ROUND_HALF_UP))
        bins[i]+=t.size
        volume+=t.size
        weighted+=t.price*t.size
    out={"start":start,"end":end,"volume":volume,"vwap":None,"poc":None,
         "vah":None,"val":None,"value_fraction_actual":None,"levels":[],"hvn":[],"lvn":[]}
    if not bins:
        return out
    price=lambda i:float(tick*i)
    poc=min(bins,key=lambda i:(-bins[i],i))
    lo=hi=poc
    covered=bins[poc]
    # Expand to adjacent occupied levels; empty gaps have zero volume.
    keys=sorted(bins)
    left=right=keys.index(poc)
    while covered<volume*value_fraction and (left>0 or right<len(keys)-1):
        l=bins[keys[left-1]] if left>0 else -1
        r=bins[keys[right+1]] if right<len(keys)-1 else -1
        if l>=r:
            left-=1
            lo=keys[left]
            covered+=l
        else:
            right+=1
            hi=keys[right]
            covered+=r
    hvn=[]; lvn=[]
    for i in keys:
        if i-1 not in bins or i+1 not in bins:
            continue
        if bins[i]>max(bins[i-1],bins[i+1]):
            hvn.append(price(i))
        if bins[i]<min(bins[i-1],bins[i+1]):
            lvn.append(price(i))
    out.update(vwap=weighted/volume,poc=price(poc),vah=price(hi),val=price(lo),
               value_fraction_actual=covered/volume,hvn=hvn,lvn=lvn,
               levels=[{"price":price(i),"volume":bins[i]} for i in keys])
    return out

def location(price, p):
    if not math.isfinite(price) or price<=0:
        raise ValueError("invalid price")
    if p["val"] is None:
        return "unknown"
    if price>p["vah"]:
        return "above_value"
    if price<p["val"]:
        return "below_value"
    return "inside_value"
