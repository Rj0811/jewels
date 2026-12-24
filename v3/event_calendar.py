"""Versioned, user-supplied scheduled event risk; never a live news feed."""
import hashlib
import json
import math
from pathlib import Path

def number(v):
    return type(v) in (int,float) and math.isfinite(v)

class Calendar:
    def __init__(self,data,symbol):
        required={"symbol","source","published_at","coverage_start","coverage_end",
                  "before_seconds","after_seconds","events"}
        if not isinstance(data,dict) or set(data)!=required or data["symbol"]!=symbol:
            raise ValueError("invalid calendar schema or symbol")
        if not isinstance(data["source"],str) or not data["source"].strip():
            raise ValueError("calendar source required")
        pub,start,end,before,after=(data[k] for k in ("published_at","coverage_start","coverage_end","before_seconds","after_seconds"))
        if not all(number(v) for v in (pub,start,end,before,after)) or not 0<pub<=end or not 0<start<end or not 0<=before<=86400 or not 0<=after<=86400:
            raise ValueError("invalid calendar times or buffers")
        events=data["events"]
        if not isinstance(events,list) or len(events)>10000:
            raise ValueError("invalid event list")
        ids=set()
        for e in events:
            if not isinstance(e,dict) or set(e)!={"id","title","scheduled_at","known_at","impact"}:
                raise ValueError("invalid event schema")
            if any(not isinstance(e[k],str) or not e[k].strip() for k in ("id","title")) or e["id"] in ids:
                raise ValueError("invalid or duplicate event id")
            if e["impact"] not in ("high","medium","low") or not all(number(e[k]) for k in ("scheduled_at","known_at")) or not 0<e["known_at"]<=min(pub,e["scheduled_at"]) or not start<=e["scheduled_at"]<=end:
                raise ValueError("invalid event times or impact")
            ids.add(e["id"])
        canonical=json.dumps(data,sort_keys=True,allow_nan=False)
        self._data=json.loads(canonical)
        self.id=hashlib.sha256(canonical.encode()).hexdigest()
        self.symbol=symbol

    def assess(self,now):
        d=self._data
        base=dict(calendar_id=self.id,source=d["source"],status="unknown",entry_allowed=False,
                  active_events=[],execution_enabled=False)
        if not number(now) or now<d["published_at"]:
            return dict(base,reason="calendar version not yet available")
        if now-d["after_seconds"]<d["coverage_start"] or now+d["before_seconds"]>d["coverage_end"]:
            return dict(base,reason="calendar guard window outside declared coverage")
        active=[dict(e) for e in d["events"] if e["impact"]=="high"
                and e["scheduled_at"]-d["before_seconds"]<=now<=e["scheduled_at"]+d["after_seconds"]]
        if active:
            return dict(base,status="blackout",active_events=active,reason="scheduled high-impact event window")
        return dict(base,status="clear",entry_allowed=True,reason="no scheduled high-impact event in supplied coverage")

def load_calendar(path,symbol):
    with Path(path).open(encoding="utf-8") as f:
        return Calendar(json.load(f),symbol)

def event_risk(calendar,now):
    return calendar.assess(now) if calendar else dict(status="not_configured",entry_allowed=True,
        active_events=[],reason="no scheduled event filter configured",execution_enabled=False)
