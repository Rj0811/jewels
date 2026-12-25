"""Bounded, read-only coverage of observed market and supervised paper streams."""
import argparse
from collections import Counter
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import sys
import time

from forward_supervisor import SESSION_KINDS


def number(v):
    return type(v) in (int, float) and math.isfinite(v)


class Stream:
    """Only credit time between consecutive qualifying observations; never extrapolate."""
    def __init__(self, gap):
        self.gap = gap
        self.previous = None
        self.joinable = False
        self.spans = []
        self.counts = Counter()
        self.max_gap = 0.0

    def cut(self):
        self.previous = None
        self.joinable = False

    def add(self, ts, obs, *, strict=False):
        self.counts["observations"] += 1
        if not all(number(v) for v in (ts, obs)) or not 0 <= obs-ts <= self.gap:
            self.counts["stale_or_invalid"] += 1
            self.cut()
            return
        if self.previous is not None:
            old_ts, old_obs = self.previous
            gap = max(ts-old_ts, obs-old_obs)
            self.max_gap = max(self.max_gap, gap)
            if ts < old_ts or obs < old_obs or (strict and ts == old_ts):
                self.counts["regressions"] += 1
                self.joinable = False
            elif gap > self.gap:
                self.counts["gaps"] += 1
                self.joinable = False
            elif old_obs < obs:
                if self.joinable and self.spans and self.spans[-1][1] == old_obs:
                    self.spans[-1] = (self.spans[-1][0], obs)
                else:
                    self.spans.append((old_obs, obs))
                self.joinable = True
        self.previous = (ts, obs)

    def intervals(self):
        return merge(self.spans)

    def report(self):
        spans = self.intervals()
        return dict(observations=self.counts["observations"], stale_or_invalid=self.counts["stale_or_invalid"],
                    gaps=self.counts["gaps"], regressions=self.counts["regressions"],
                    max_observed_gap_seconds=self.max_gap, **coverage(spans))


def merge(spans):
    out = []
    for a, b in sorted(spans):
        if out and a < out[-1][1]:
            out[-1] = (out[-1][0], max(b, out[-1][1]))
        else:
            out.append((a,b))
    return out


def intersection(a,b):
    out=[]
    i=j=0
    while i<len(a) and j<len(b):
        x,y=max(a[i][0],b[j][0]),min(a[i][1],b[j][1])
        if x<y:
            out.append((x,y))
        if a[i][1]<b[j][1]:
            i+=1
        else:
            j+=1
    return merge(out)


def coverage(spans):
    return dict(covered_seconds=sum((b-a for a,b in spans),0.0),
                longest_continuous_seconds=max((b-a for a,b in spans),default=0.0),
                span_count=len(spans))


def inspect_connection(db,symbol,*,start,end,role,book_gap=5,trade_gap=30,heartbeat_gap=20,now=None):
    """Caller owns a pinned read transaction. Window is half-open [start,end)."""
    now=time.time() if now is None else now
    if (not isinstance(symbol,str) or not symbol.strip() or role not in ("recording","paper")
            or not all(number(v) for v in (start,end,now,book_gap,trade_gap,heartbeat_gap))
            or not 0<start<end<=now or end-start>31*86400
            or not 0<book_gap<=5 or not 0<trade_gap<=30 or not 0<heartbeat_gap<=20):
        raise ValueError("invalid operational window or continuity limits")
    wall,cpu=time.perf_counter(),time.process_time()
    through=db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE symbol=?",(symbol,)).fetchone()[0]
    streams={"book":Stream(book_gap),"trade":Stream(trade_gap)}
    hb=Stream(heartbeat_gap)
    counts=Counter()
    issues=Counter()
    sid=None
    halted=False
    blocked_session=False
    prior_obs=None
    def cut():
        for s in (*streams.values(),hb):
            s.cut()
    def payload(raw):
        p=json.loads(raw)
        if not isinstance(p,dict) or p.get("execution_enabled") is not False or not isinstance(p.get("session_id"),str) or not p["session_id"]:
            raise ValueError("invalid session event")
        return p
    def begin(p):
        nonlocal sid,blocked_session
        sid=p["session_id"]
        if type(p.get("recovered_open_position")) is not bool or type(p.get("prior_session_unclosed")) is not bool:
            raise ValueError("invalid session recovery flags")
        blocked_session=p["recovered_open_position"] or p["prior_session_unclosed"]
        gap=p.get("max_book_gap")
        if not number(gap) or not 0<gap<=5:
            raise ValueError("invalid session book gap")
        streams["book"].gap=min(book_gap,gap)
    if role=="paper":
        # Context establishes eligibility only; no pre-window observation earns coverage.
        prior=db.execute("SELECT kind,payload FROM events WHERE symbol=? AND seq<=? AND observed_ts<? AND kind IN ('paper_session_start','paper_session_end') ORDER BY seq DESC LIMIT 1",(symbol,through,start)).fetchone()
        halted=db.execute("SELECT 1 FROM events WHERE symbol=? AND seq<=? AND observed_ts<? AND kind='paper_supervisor_halt' LIMIT 1",(symbol,through,start)).fetchone() is not None
        # A halted heartbeat/end is durable evidence even if the dedicated
        # halt marker could not be persisted (e.g. transient disk failure).
        for kind in ("paper_session_status","paper_session_end"):
            row=db.execute("SELECT payload FROM events WHERE symbol=? AND seq<=? AND observed_ts<? AND kind=? ORDER BY seq DESC LIMIT 1",(symbol,through,start,kind)).fetchone()
            if row:
                try:
                    p=payload(row[0])
                    halted=halted or p.get("state")=="halted" or p.get("halted") is True
                except (ValueError,TypeError,KeyError):
                    issues["invalid_prior_session"]+=1
        if prior and prior[0]=="paper_session_start":
            try:
                begin(payload(prior[1]))
            except (ValueError,TypeError,KeyError):
                sid=None
                issues["invalid_prior_session"]+=1
    kinds=("book","trade","feed_reset")+SESSION_KINDS
    args=(symbol,through,start,end,*kinds)
    rows=db.execute("SELECT kind,exchange_ts,observed_ts,payload FROM events WHERE symbol=? AND seq<=? AND observed_ts>=? AND observed_ts<? AND kind IN ("+",".join("?" for _ in kinds)+") ORDER BY seq",args)
    for kind,ts,obs,raw in rows:
        counts[kind]+=1
        if not number(obs) or (prior_obs is not None and obs<prior_obs):
            issues["observation_regression"]+=1
            cut()
        prior_obs=obs
        if kind=="feed_reset":
            cut()
            continue
        if kind in SESSION_KINDS:
            if role=="recording":
                issues["session_event_in_recording"]+=1
                cut()
                continue
            try:
                p=payload(raw)
                if kind=="paper_session_start":
                    if sid is not None or p.get("prior_session_unclosed") is not False:
                        counts["unclean_session_starts"]+=1
                    if p.get("recovered_open_position") is not False:
                        counts["recovered_exposure_starts"]+=1
                    cut()
                    begin(p)
                elif kind=="paper_supervisor_halt":
                    halted=True
                    cut()
                    if p["session_id"]!=sid:
                        issues["orphan_session_event"]+=1
                elif p["session_id"]!=sid:
                    issues["orphan_session_event"]+=1
                    cut()
                elif kind=="paper_session_end":
                    halted=halted or p.get("halted") is True
                    cut()
                    sid=None
                    if p.get("halted") is False and p.get("open_position") is False:
                        counts["clean_session_ends"]+=1
                    else:
                        counts["unclean_session_ends"]+=1
                elif kind=="paper_session_status":
                    if p.get("state")=="halted":
                        halted=True
                        cut()
                    last=p.get("last_book_observed")
                    if (not halted and not blocked_session and p.get("state")=="observing" and number(last)
                            and 0<=obs-last<=streams["book"].gap and number(ts) and ts==obs):
                        hb.add(obs,obs,strict=True)
                    else:
                        counts["non_observing_or_stale_heartbeats"]+=1
                        hb.cut()
            except (ValueError,TypeError,KeyError):
                issues["invalid_session_event"]+=1
                cut()
                # Do not credit market data under unknown supervision.
                sid=None
            continue
        if role=="paper" and (sid is None or halted or blocked_session):
            counts["market_events_outside_supervision"]+=1
            continue
        streams[kind].add(ts,obs,strict=kind=="book")
    joint=intersection(streams["book"].intervals(),streams["trade"].intervals())
    evidence=intersection(joint,hb.intervals()) if role=="paper" else joint
    result=coverage(evidence)
    requested=end-start
    result.update(requested_seconds=requested, uncovered_seconds=max(0,requested-result["covered_seconds"]),
                  coverage_fraction=min(1,result["covered_seconds"]/requested))
    # This is observed continuity, not a claim that a process was up or a venue delivered every event.
    return dict(schema_version=1,mode="operational_reliability",role=role,symbol=symbol,
                start=start,end=end,checked_at=now,through_seq=through,
                settings=dict(book_gap=book_gap,trade_gap=trade_gap,heartbeat_gap=heartbeat_gap),
                counts=dict(counts),issues=dict(issues),streams={k:s.report() for k,s in streams.items()},
                heartbeat=hb.report() if role=="paper" else None,market_joint_coverage=coverage(joint),
                observed_coverage=result,durable_halt_observed=halted if role=="paper" else None,
                status="invalid_observations" if issues or any(s.counts["regressions"] for s in (*streams.values(),hb)) else
                    "observed" if result["covered_seconds"]>0 else "no_continuous_evidence",
                profiling=dict(rows_scanned=sum(counts[k] for k in kinds),
                    logical_database_bytes=db.execute("PRAGMA page_count").fetchone()[0]*db.execute("PRAGMA page_size").fetchone()[0],
                    scan_wall_seconds=time.perf_counter()-wall,scan_cpu_seconds=time.process_time()-cpu),
                payload_audit_performed=False,completeness_verified=False,process_uptime_verified=False,
                execution_enabled=False,live_probability=None,live_trading_ready=False)


def run(path,symbol,**kwargs):
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("BEGIN")
        return inspect_connection(db,symbol,**kwargs)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True);p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--role",choices=("recording","paper"),required=True)
    for k in ("start","end"):
        p.add_argument("--"+k,type=float,required=True)
    p.add_argument("--book-gap",type=float,default=5);p.add_argument("--trade-gap",type=float,default=30)
    p.add_argument("--heartbeat-gap",type=float,default=20)
    p.add_argument("--out",required=True)
    a=vars(p.parse_args())
    try:
        path=Path(a.pop("db"));out=Path(a.pop("out"))
        if out.exists():
            raise ValueError("output already exists")
        report=run(path,**a)
        with out.open("x",encoding="utf-8") as f:
            f.write(json.dumps(report,indent=2,allow_nan=False)+"\n")
        print(json.dumps(dict(status=report["status"],coverage=report["observed_coverage"],execution_enabled=False)))
        return int(report["status"]!="observed")
    except (OSError,ValueError,TypeError,sqlite3.Error) as exc:
        p.error(str(exc))


if __name__=="__main__":
    sys.exit(main())
