"""Audit recorded market events without modifying the journal."""
import argparse
import json
import math
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from clock import market_time

def audit(path,symbol,book_gap=10):
    if not math.isfinite(book_gap) or book_gap<=0:
        raise ValueError("invalid book gap")
    counts=Counter()
    issues=Counter()
    previous={}
    last_observed=None
    first=None
    last=None
    max_book_gap=0.0
    max_trade_age=0.0
    uri=Path(path).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True)) as db:
        integrity=db.execute("PRAGMA quick_check").fetchall()
        for kind,ts,obs,raw in db.execute("SELECT kind,exchange_ts,observed_ts,payload FROM events WHERE symbol=? ORDER BY seq",(symbol,)):
            counts[kind]+=1
            if not all(math.isfinite(v) for v in (ts,obs)):
                issues["nonfinite_timestamp"]+=1
                continue
            first=obs if first is None else min(first,obs)
            last=obs if last is None else max(last,obs)
            if last_observed is not None and obs<last_observed:
                issues["observation_regression"]+=1
            last_observed=obs
            if kind=="feed_reset":
                previous.clear()
                if json.loads(raw).get("reason")=="feed_interrupted":
                    issues["unexpected_reset"]+=1
                continue
            if kind not in ("trade","book"):
                continue
            age=obs-ts
            if not 0<=age<=30:
                issues["invalid_market_age"]+=1
            p=json.loads(raw)
            source=p.get("source_exchange_ts",ts)
            try:
                timing=market_time(source,obs)
                if timing["effective_ts"]!=ts:
                    issues["invalid_effective_timestamp"]+=1
            except (ValueError,TypeError):
                issues["invalid_source_timestamp"]+=1
                source=ts
            old=previous.get(kind)
            if old is not None:
                if source<old or (kind=="book" and source==old):
                    issues["market_timestamp_regression"]+=1
                if kind=="book":
                    gap=source-old
                    max_book_gap=max(max_book_gap,gap)
                    if gap>book_gap:
                        issues["book_gap"]+=1
            previous[kind]=source
            try:
                p=json.loads(raw)
                if kind=="trade":
                    max_trade_age=max(max_trade_age,age)
                    if not all(math.isfinite(float(p[k])) and float(p[k])>0 for k in ("price","size")) or p["side"] not in ("buy","sell"):
                        raise ValueError("invalid trade")
                else:
                    sides=[]
                    for key in ("buy","sell"):
                        levels=[(float(x["price"]),float(x["size"])) for x in p[key]]
                        if any(not math.isfinite(a) or not math.isfinite(b) or a<=0 or b<0 for a,b in levels):
                            raise ValueError("invalid book")
                        if len({a for a,b in levels})!=len(levels):
                            raise ValueError("duplicate level")
                        sides.append([a for a,b in levels if b>0])
                    if not all(sides) or max(sides[0])>=min(sides[1]):
                        raise ValueError("crossed or empty book")
            except (ValueError,TypeError,KeyError,OverflowError):
                issues["invalid_"+kind+"_payload"]+=1
    return dict(symbol=symbol,counts=dict(counts),issues=dict(issues),
                sqlite_ok=integrity==[("ok",)],first_observed=first,last_observed=last,
                elapsed_seconds=None if first is None else last-first,
                max_book_gap_seconds=max_book_gap,max_trade_age_seconds=max_trade_age,
                reset_markers=counts["feed_reset"],
                basic_quality_check=bool(counts["book"] and counts["trade"] and not issues and integrity==[("ok",)]),
                completeness_verified=False,execution_enabled=False)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--db",required=True)
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--book-gap",type=float,default=10)
    a=p.parse_args()
    result=audit(a.db,a.symbol,a.book_gap)
    print(json.dumps(result,indent=2,allow_nan=False))
    raise SystemExit(0 if result["basic_quality_check"] else 1)

if __name__=="__main__":
    main()
