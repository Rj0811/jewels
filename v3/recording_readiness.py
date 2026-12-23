"""Conservative, read-only recording coverage monitor; never authorizes orders."""
import argparse
from bisect import bisect_right
from collections import deque
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import sys
import time
from audit import audit_connection
from regime import Bar, classify
from structure import structure
from walk_forward import _settings
from research_runner import write_json


class Runs:
    """Observed stream spans, with no interpolation across excessive silence."""
    def __init__(self, gap, age):
        self.gap, self.age = gap, age
        self.spans=[]
        self.current=None
        self.last=None
        self.max_gap=0.0
        self.breaks=0
        self.stale=0

    def cut(self):
        if self.current is not None:
            self.spans.append(tuple(self.current))
        self.current=None
        self.last=None

    def add(self, ts, obs):
        if not all(math.isfinite(t) for t in (ts,obs)) or not 0<=obs-ts<=self.age:
            self.stale+=1
            self.cut()
            return
        if self.last is not None:
            old_ts,old_obs=self.last
            gap=max(ts-old_ts,obs-old_obs)
            self.max_gap=max(self.max_gap,gap)
            if gap>self.gap or ts<old_ts or obs<old_obs:
                self.breaks+=1
                self.cut()
        if self.current is None:
            self.current=[obs,obs]
        else:
            self.current[1]=obs
        self.last=(ts,obs)


def intersect(a,b):
    """Both independently observed streams must bracket a common interval."""
    i=j=0
    while i<len(a) and j<len(b):
        lo=max(a[i][0],b[j][0])
        hi=min(a[i][1],b[j][1])
        if lo<hi:
            yield lo,hi
        if a[i][1]<b[j][1]:
            i+=1
        else:
            j+=1


def covers(spans,starts,start,end):
    i=bisect_right(starts,start)-1
    return i>=0 and spans[i][1]>=end


def _bar(raw,ts,obs,bars):
    p=json.loads(raw)
    interval=p["interval"]
    if (interval not in bars or not math.isfinite(ts) or ts%interval
            or ts+interval>obs):
        raise ValueError("invalid closed bar")
    b=Bar(ts,*[float(p[k]) for k in ("open","high","low","close")])
    if not all(math.isfinite(v) for v in (b.open,b.high,b.low,b.close)) or not 0<b.low<=min(b.open,b.close)<=max(b.open,b.close)<=b.high:
        raise ValueError("invalid OHLC")
    target=bars[interval]
    if target and ts<=target[-1].ts:
        raise ValueError("unordered or duplicate bar")
    target.append(b)


def _bar_summary(bars,as_of):
    out={}
    for interval,series in bars.items():
        b=list(series)
        contiguous=0
        for n in range(len(b)-1,-1,-1):
            if n<len(b)-1 and b[n+1].ts-b[n].ts!=interval:
                break
            contiguous+=1
        fresh=bool(b and as_of is not None and 0<=as_of-b[-1].ts-interval<interval)
        out[str(interval)]=dict(retained=len(b),contiguous_tail=contiguous,
                                latest_close=b[-1].ts+interval if b else None,
                                fresh_at_recorded_time=fresh,
                                structure_ready=bool(as_of is not None and structure(b,as_of,interval)["ready"]))
        if interval==60:
            out[str(interval)]["regime_ready"]=bool(as_of is not None and classify(b,as_of)["regime"]!="unknown")
    return out


def inspect_connection(db,symbol,*,start,end,train_seconds,test_seconds,
                       horizon=3600,max_book_gap=5,max_trade_gap=30,now=None):
    folds,_=_settings(start,end,train_seconds,test_seconds,horizon,max_book_gap,0,1)
    if not math.isfinite(max_trade_gap) or max_trade_gap<=0 or max_book_gap>10:
        raise ValueError("invalid continuity limits")
    now=time.time() if now is None else now
    if not math.isfinite(now) or now<=0:
        raise ValueError("invalid monitor time")
    quality=audit_connection(db,symbol)
    last_seq=db.execute("SELECT MAX(seq) FROM events WHERE symbol=?",(symbol,)).fetchone()[0]
    spans=[]
    invalid_bars=0
    segment_count=0
    totals=dict(book_breaks=0,trade_breaks=0,stale_books=0,stale_trades=0,
                max_book_gap_seconds=0.0,max_trade_gap_seconds=0.0)

    def streams():
        return Runs(max_book_gap,max_book_gap),Runs(max_trade_gap,min(30,max_trade_gap))

    def finish(book,trade):
        book.cut()
        trade.cut()
        spans.extend(intersect(book.spans,trade.spans))
        for name,r in (("book",book),("trade",trade)):
            totals[name+"_breaks"]+=r.breaks
            totals["stale_"+name+"s"]+=r.stale
            k="max_"+name+"_gap_seconds"
            totals[k]=max(totals[k],r.max_gap)

    book,trade=streams()
    bars={60:deque(maxlen=500),300:deque(maxlen=500)}
    as_of=None
    latest={}
    has_events=False
    for kind,ts,obs,raw in db.execute(
            "SELECT kind,exchange_ts,observed_ts,CASE WHEN kind='bar' THEN payload END FROM events WHERE symbol=? "
            "AND kind IN ('feed_reset','book','trade','bar') ORDER BY seq",(symbol,)):
        if kind=="feed_reset":
            if has_events:
                finish(book,trade)
                segment_count+=1
            book,trade=streams()
            bars={60:deque(maxlen=500),300:deque(maxlen=500)}
            as_of=None
            latest={}
            has_events=True
            continue
        has_events=True
        if not all(math.isfinite(t) for t in (ts,obs)):
            continue  # Strict audit records this failure.
        as_of=obs if as_of is None else max(as_of,obs)
        if kind=="bar":
            try:
                _bar(raw,ts,obs,bars)
            except (ValueError,TypeError,KeyError,OverflowError,AttributeError):
                invalid_bars+=1
            continue
        latest[kind]=(ts,obs)
        (book if kind=="book" else trade).add(ts,obs)
    if has_events:
        finish(book,trade)
        segment_count+=1
    allowed=bool(quality["sqlite_ok"] and not (set(quality["issues"])-{"unexpected_reset"}) and invalid_bars==0)
    # Never treat invalid audit rows as usable coverage. Keep reset-separated spans distinct.
    usable=spans if allowed else []
    starts=[lo for lo,hi in usable]
    covered=sum(max(0,min(end,hi)-max(start,lo)) for lo,hi in usable)
    details=[]
    for i in range(folds):
        lo=start+i*test_seconds
        mid=lo+train_seconds
        hi=mid+test_seconds
        details.append(dict(index=i+1,development_start=lo,holdout_start=mid,holdout_end=hi,
                            continuous_coverage=covers(usable,starts,lo,hi)))
    ready_folds=sum(f["continuous_coverage"] for f in details)
    bounded=covers(usable,starts,start,end)
    def recent(kind,limit):
        value=latest.get(kind)
        return bool(value and 0<=now-value[0]<=limit and 0<=now-value[1]<=limit)
    bar_status=_bar_summary(bars,as_of)
    reasons=[]
    if not allowed: reasons.append("audit or closed-bar integrity failure")
    if ready_folds<folds: reasons.append("one or more folds lack continuous observed book and trade coverage")
    if not bounded: reasons.append("requested paper interval is not one continuous observed span")
    if not quality["basic_quality_check"]: reasons.append("strict recording audit not passed")
    if not reasons: reasons.append("coverage preflight passed; run actual validation")
    # Research preflight is not a prediction, feature warm-up proof, or validation result.
    return dict(schema_version=1,mode="recording_readiness",symbol=symbol,checked_at=now,
                status=("coverage_ready" if bounded and ready_folds==folds and quality["basic_quality_check"]
                        else "blocked" if not allowed or quality["issues"] else "waiting"),
                audit=quality,last_seq=last_seq,settings=dict(start=start,end=end,train_seconds=train_seconds,
                    test_seconds=test_seconds,horizon=horizon,max_book_gap=max_book_gap,max_trade_gap=max_trade_gap),
                coverage=dict(segment_count=segment_count,span_count=len(usable),
                    observed_joint_seconds=covered,requested_seconds=end-start,coverage_fraction=min(1,covered/(end-start)),
                    longest_span_seconds=max((hi-lo for lo,hi in usable),default=0),
                    recent_spans=[dict(start=lo,end=hi) for lo,hi in usable[-20:]],
                    folds_planned=folds,folds_covered=ready_folds,folds=details,
                    paper_interval_covered=bounded),
                continuity=dict(totals,invalid_bars=invalid_bars),
                latest_segment=dict(as_of=as_of,book_recent=recent("book",max_book_gap),
                    trade_recent=recent("trade",min(max_trade_gap,30)),bars=bar_status),
                reasons=reasons,completeness_verified=False,execution_enabled=False,
                live_probability=None,paper_trading_ready=False)


def inspect(path,symbol,**kwargs):
    if not isinstance(symbol,str) or not symbol.strip():
        raise ValueError("symbol required")
    uri=Path(path).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True,timeout=5)) as db:
        db.execute("BEGIN")
        return inspect_connection(db,symbol,**kwargs)


def read_report(path,symbol,now=None):
    """Read only a configured report file, never scan the journal on HTTP polling."""
    if not path:
        return dict(status="not_configured",execution_enabled=False)
    now=time.time() if now is None else now
    try:
        with Path(path).open("rb") as f:
            raw=f.read(2*1024*1024+1)
        if len(raw)>2*1024*1024:
            raise ValueError("oversized report")
        data=json.loads(raw)
        if (data["schema_version"]!=1 or data["mode"]!="recording_readiness" or data["symbol"]!=symbol
                or data["execution_enabled"] is not False or data["live_probability"] is not None
                or data["completeness_verified"] is not False or data["paper_trading_ready"] is not False
                or data["status"] not in ("coverage_ready","waiting","blocked","error")):
            raise ValueError("incompatible readiness report")
        if data["status"]!="error":
            c=data["coverage"]
            a=data["audit"]
            if (a["symbol"]!=symbol or not isinstance(c["folds"],list)
                    or type(c["folds_planned"])!=int or not 1<=c["folds_planned"]<=1000
                    or len(c["folds"])!=c["folds_planned"]
                    or c["folds_covered"]!=sum(f["continuous_coverage"] is True for f in c["folds"])
                    or not 0<=c["coverage_fraction"]<=1
                    or not isinstance(data["continuity"],dict) or not isinstance(data["latest_segment"],dict)):
                raise ValueError("malformed coverage summary")
            if data["status"]=="coverage_ready" and not (
                    a["basic_quality_check"] is True and c["paper_interval_covered"] is True
                    and c["folds_covered"]==c["folds_planned"]):
                raise ValueError("contradictory readiness report")
        age=now-data["checked_at"]
        if not math.isfinite(age) or age<0:
            raise ValueError("invalid report time")
        json.dumps(data,allow_nan=False)
        interval=data.get("watch_seconds",0)
        if not math.isfinite(interval) or interval<0:
            raise ValueError("invalid watch interval")
        return dict(data,report_age_seconds=age,report_stale=age>max(120,2*interval))
    except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError,RecursionError):
        return dict(status="unavailable",execution_enabled=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True)
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--out",help="Optional atomic readiness JSON status file")
    for name in ("start","end","train-seconds","test-seconds"):
        p.add_argument("--"+name,type=float,required=True)
    p.add_argument("--horizon",type=float,default=3600)
    p.add_argument("--max-book-gap",type=float,default=5)
    p.add_argument("--max-trade-gap",type=float,default=30)
    p.add_argument("--watch-seconds",type=float,default=0,help="Repeat checks (minimum 30 seconds)")
    a=vars(p.parse_args())
    path=a.pop("db")
    symbol=a.pop("symbol")
    out=a.pop("out")
    interval=a.pop("watch_seconds")
    try:
        _settings(a["start"],a["end"],a["train_seconds"],a["test_seconds"],a["horizon"],a["max_book_gap"],0,1)
        if not math.isfinite(interval) or (interval!=0 and interval<30):
            raise ValueError("watch interval must be zero or at least 30 seconds")
        if not math.isfinite(a["max_trade_gap"]) or a["max_trade_gap"]<=0 or a["max_book_gap"]>10:
            raise ValueError("invalid continuity limits")
        if out and Path(out).resolve() in {Path(str(Path(path).resolve())+suffix) for suffix in ("","-wal","-shm","-journal")}:
            raise ValueError("readiness output cannot overwrite journal or sidecars")
    except (ValueError,OSError) as exc:
        p.error(str(exc))
    while True:
        try:
            r=inspect(path,symbol,**a)
        except (ValueError,TypeError,sqlite3.Error,OSError) as exc:
            r=dict(schema_version=1,mode="recording_readiness",symbol=symbol,checked_at=time.time(),
                   status="error",reasons=[str(exc)],completeness_verified=False,
                   execution_enabled=False,live_probability=None,paper_trading_ready=False)
        r["watch_seconds"]=interval
        try:
            if out:
                write_json(Path(out),r)
            print(json.dumps(r,allow_nan=False),flush=True)
        except (OSError,ValueError) as exc:
            p.error(str(exc))
        if not interval:
            raise SystemExit(0 if r["status"]=="coverage_ready" else 2 if r["status"]=="error" else 1)
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            return


if __name__=="__main__":
    main()
