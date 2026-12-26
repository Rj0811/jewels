"""Build complete closed UTC buckets from the authoritative minute file."""
from collections import deque
from historical_import import Candle,INTERVALS
from structure import structure

def combine(rows,start):
    return Candle(start,rows[0].open,max(b.high for b in rows),min(b.low for b in rows),
                  rows[-1].close,sum(b.volume for b in rows))

def aggregate(rows,interval):
    if interval not in INTERVALS[1:]:raise ValueError("invalid higher interval")
    bucket=[];start=None
    for b in rows:
        t=b.ts//interval*interval
        if t!=start:
            bucket=[];start=t
        bucket.append(b)
        if b.ts+60==t+interval and len(bucket)==interval//60 and all(x.ts==t+i*60 for i,x in enumerate(bucket)):
            yield combine(bucket,t)

def compare_higher(one,higher,interval):
    """Independent OHLC check; volume units can differ and are not fused."""
    derived={b.ts:b for b in aggregate(one,interval)}
    common=bad=volume_differences=0;examples=[]
    for b in higher:
        a=derived.get(b.ts)
        if a is None:continue
        common+=1
        if any(abs(getattr(a,k)-getattr(b,k))>1e-6 for k in ("open","high","low","close")):
            bad+=1
            if len(examples)<10:examples.append(b.ts)
        if abs(a.volume-b.volume)>1e-6:volume_differences+=1
    return dict(interval=interval,matched_timestamps=common,ohlc_mismatches=bad,
        volume_differences=volume_differences,derived_only=len(derived)-common,
        supplied_only=len(higher)-common,mismatch_examples=examples,used_for_signals=False)

class Frames:
    def __init__(self):
        self.previous=None
        self.series={i:deque(maxlen=180 if i==60 else 100) for i in INTERVALS}
        self.pending={i:[] for i in INTERVALS[1:]}
        self.cache={}
    def advance(self,b):
        gap=self.previous is not None and b.ts!=self.previous+60
        if gap:
            for q in self.series.values():q.clear()
            for q in self.pending.values():q.clear()
            self.cache.clear()
        self.previous=b.ts
        self.series[60].append(b)
        now=b.ts+60
        for i,q in self.pending.items():
            start=b.ts//i*i
            if q and q[0].ts//i*i!=start:q.clear()
            q.append(b)
            if now==start+i:
                if len(q)==i//60 and q[0].ts==start:
                    self.series[i].append(combine(q,start));self.cache.pop(i,None)
                q.clear()
        return gap
    def result(self,i,now):
        q=self.series[i]
        if not q or now-(q[-1].ts+i)>=i:
            return dict(ready=False,bias="unknown",swings=[],events=[])
        if i==60:return structure(list(q),now,interval=i)
        if i not in self.cache:self.cache[i]=structure(list(q),now,interval=i)
        return self.cache[i]
