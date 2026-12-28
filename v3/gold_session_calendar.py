"""Research-only reference calendar; actual Binance/Delta availability may differ."""
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")


class GoldCalendar:
    """Trade date is the NY date of session close; no synthetic weekend bars."""
    def __init__(self, overrides=None, coverage=None, source_note=None):
        self.overrides = overrides or {}
        self.coverage = coverage
        self.source_note = source_note
        for day, value in self.overrides.items():
            if date.fromisoformat(day).isoformat()!=day:
                raise ValueError("noncanonical calendar date")
            if value is not None:
                close = time.fromisoformat(value)
                if close.tzinfo is not None or close.second or close.microsecond or not time(0)<close<=time(17):
                    raise ValueError("invalid early close (NY local HH:MM)")

    @classmethod
    def load(cls, path):
        if path is None:
            return cls()
        data=json.loads(Path(path).read_text(encoding="utf-8"))
        if set(data)!={"coverage_start","coverage_end","overrides","source_note"}:
            raise ValueError("calendar schema mismatch")
        a,b=date.fromisoformat(data["coverage_start"]),date.fromisoformat(data["coverage_end"])
        if a>b or any(not a<=date.fromisoformat(d)<=b for d in data["overrides"]):
            raise ValueError("calendar coverage mismatch")
        return cls(data["overrides"],(a,b),data["source_note"])

    def bounds(self, day):
        if self.coverage and not self.coverage[0]<=day<=self.coverage[1]:
            raise ValueError("session date outside calendar coverage")
        if day.weekday()>=5 or self.overrides.get(day.isoformat(),"17:00") is None:
            return None
        close=time.fromisoformat(self.overrides.get(day.isoformat(),"17:00"))
        start=datetime.combine(day-timedelta(days=1),time(18),NY)
        end=datetime.combine(day,close,NY)
        return int(start.timestamp()*1000),int(end.timestamp()*1000)

    def sessions(self, start, end):
        d=date.fromisoformat(start);last=date.fromisoformat(end)
        if d>last or (last-d).days>366:
            raise ValueError("invalid session range (maximum 367 dates)")
        while d<=last:
            b=self.bounds(d)
            if b is not None:
                yield d.isoformat(),*b
            d+=timedelta(days=1)


def utc_days(start,end):
    d=datetime.fromtimestamp(start/1000,timezone.utc).date()
    last=datetime.fromtimestamp((end-1)/1000,timezone.utc).date()
    while d<=last:
        yield d.isoformat()
        d+=timedelta(days=1)
