"""Read-only, strict UTC OHLCV import. No invented trades or quotes."""
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path

FIELDS=("timestamp","open","high","low","close","volume")
INTERVALS=(60,300,900,3600)

@dataclass(frozen=True,slots=True)
class Candle:
    ts:int
    open:float
    high:float
    low:float
    close:float
    volume:float

def utc_timestamp(value):
    try:
        dt=datetime.fromisoformat(value.replace("Z","+00:00"))
        if dt.tzinfo is None or dt.utcoffset() is None or dt.microsecond:
            raise ValueError("explicit timezone and whole seconds required")
        return int(dt.timestamp())
    except (ValueError,OverflowError,AttributeError) as exc:
        raise ValueError("invalid timezone-aware timestamp: "+str(value)) from exc

def iso(ts):
    return datetime.fromtimestamp(ts,timezone.utc).isoformat().replace("+00:00","Z")

def digest_file(path):
    h=hashlib.sha256()
    with open(path,"rb") as src:
        for chunk in iter(lambda:src.read(1024*1024),b""):
            h.update(chunk)
    return h.hexdigest()

def load_csv(path,interval,stamp):
    if interval not in INTERVALS or stamp not in ("open","close"):
        raise ValueError("explicit candle interval and timestamp convention required")
    path=Path(path)
    before=digest_file(path)
    bars=[];gaps=missing=0;largest=0
    with path.open("r",encoding="utf-8-sig",newline="") as src:
        reader=csv.DictReader(src)
        if tuple(reader.fieldnames or ())!=FIELDS:
            raise ValueError("CSV columns must be exactly "+",".join(FIELDS))
        for line,r in enumerate(reader,2):
            try:
                if None in r or any(r[k] is None for k in FIELDS):
                    raise ValueError("incorrect column count")
                t=utc_timestamp(r["timestamp"])-(interval if stamp=="close" else 0)
                o,h,l,c,v=(float(r[k]) for k in FIELDS[1:])
                if t%interval or not all(math.isfinite(x) for x in (o,h,l,c,v)) or not 0<l<=min(o,c)<=max(o,c)<=h or v<0:
                    raise ValueError("unaligned timestamp, invalid OHLC or volume")
                if bars:
                    delta=t-bars[-1].ts
                    if delta<=0:
                        raise ValueError("duplicate or unordered timestamp")
                    if delta>interval:
                        gaps+=1;missing+=delta//interval-1;largest=max(largest,delta-interval)
                bars.append(Candle(t,o,h,l,c,v))
            except (ValueError,TypeError,OverflowError) as exc:
                raise ValueError(f"CSV row {line}: {exc}") from exc
    if not bars:raise ValueError("empty candle file")
    if before!=digest_file(path):raise ValueError("source changed during import")
    return bars,dict(sha256=before,interval=interval,stamp=stamp,rows=len(bars),first_open=bars[0].ts,
        last_close=bars[-1].ts+interval,gaps=gaps,missing_intervals=missing,largest_gap_seconds=largest,
        completeness_verified=False,volume_definition="unverified",missing_intervals_include_possible_market_closures=True)
