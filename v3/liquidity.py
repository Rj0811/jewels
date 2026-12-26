"""Snapshot-based displayed liquidity research; no inference of cancellations or fills."""
from collections import deque
from decimal import Decimal
import math

class Liquidity:
    def __init__(self, tick_size, capacity=600, max_gap=10):
        if not math.isfinite(tick_size) or tick_size<=0 or capacity<2 or max_gap<=0:
            raise ValueError("invalid configuration")
        self.tick=Decimal(str(tick_size))
        self.history=deque(maxlen=capacity)
        self.max_gap=max_gap
    def reset(self):
        self.history.clear()
    def _levels(self, rows):
        out={}
        for row in rows:
            p,q=float(row["price"]),float(row["size"])
            if not math.isfinite(p) or not math.isfinite(q) or p<=0 or q<0:
                raise ValueError("invalid depth")
            idx=Decimal(str(p))/self.tick
            if idx!=idx.to_integral_value():
                raise ValueError("off tick price")
            i=int(idx)
            if i in out:
                raise ValueError("duplicate level")
            out[i]=q
        return {i:q for i,q in out.items() if q>0}
    def ingest(self, ts, bids, asks):
        if not math.isfinite(ts):
            raise ValueError("invalid time")
        b,a=self._levels(bids),self._levels(asks)
        if not b or not a or max(b)>=min(a):
            raise ValueError("empty or crossed book")
        if self.history:
            prev=self.history[-1]
            if ts<=prev["ts"]:
                raise ValueError("nonmonotonic snapshot")
            if ts-prev["ts"]>self.max_gap:
                self.reset()
        self.history.append({"ts":ts,"bid":b,"ask":a})
    def context_imbalance(self,now,bid,ask,quote_ts):
        """Lightweight top-ten pressure, from the very same fresh book quote."""
        if not self.history or quote_ts is None or not 0<=now-quote_ts<=5:
            return None
        cur=self.history[-1]
        b,a=cur["bid"],cur["ask"]
        if cur["ts"]!=quote_ts or float(self.tick*max(b))!=bid or float(self.tick*min(a))!=ask:
            return None
        bv=sum(b[i] for i in sorted(b,reverse=True)[:10])
        av=sum(a[i] for i in sorted(a)[:10])
        return (bv-av)/(bv+av)
    def snapshot(self, now, depth=10):
        if depth<1:
            raise ValueError("invalid depth")
        if not self.history or not 0<=now-self.history[-1]["ts"]<=self.max_gap:
            return {"fresh":False,"imbalance":None,"changes":[],"heatmap":[]}
        cur=self.history[-1]
        b,a=cur["bid"],cur["ask"]
        bv=sum(b[i] for i in sorted(b,reverse=True)[:depth])
        av=sum(a[i] for i in sorted(a)[:depth])
        changes=[]
        if len(self.history)>1:
            prev=self.history[-2]
            for side in ("bid","ask"):
                old,new=prev[side],cur[side]
                # Only compare overlapping observed price ranges; boundary
                # changes may merely reflect finite snapshot depth.
                lo=max(min(old),min(new))
                hi=min(max(old),max(new))
                for i in sorted(set(old)|set(new)):
                    if lo<=i<=hi:
                        delta=new.get(i,0)-old.get(i,0)
                        if delta:
                            changes.append({"side":side,"price":float(self.tick*i),
                                            "displayed_size_change":delta})
        return {"fresh":True,"imbalance":(bv-av)/(bv+av),
                "best_bid":float(self.tick*max(b)),"best_ask":float(self.tick*min(a)),
                "changes":changes,"heatmap":[{"ts":s["ts"],
                    "levels":[{"side":side,"price":float(self.tick*i),"size":q}
                              for side in ("bid","ask") for i,q in s[side].items()]}
                    for s in self.history]}
