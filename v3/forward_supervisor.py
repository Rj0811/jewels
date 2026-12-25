"""Durable, fail-closed supervision of the existing forward paper simulator."""
import argparse
from contextlib import closing
from dataclasses import asdict
from datetime import datetime,timezone
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import time
import uuid
from paper import recover_paper_state
from performance import summarize_paper,closed_metrics,observed_day_metrics
from audit import audit_connection

SESSION_KINDS=("paper_session_start","paper_session_end","paper_session_status","paper_supervisor_halt")


def configuration_id(paper,settings):
    data=dict(initial=paper.initial,spec=paper.spec,limits=asdict(paper.limits),
              linear_fee_rate=paper.linear_fee_rate,slippage_points=paper.slippage_points,
              exit_latency_seconds=paper.exit_latency_seconds,settings=settings)
    return hashlib.sha256(json.dumps(data,sort_keys=True,allow_nan=False).encode()).hexdigest()


def experiment_id(*,initial,spec,limits,linear_fee_rate,slippage_points,exit_latency_seconds,
                  tick,target,stop,entry_latency_seconds,max_book_gap,event_calendar_id=None):
    """Common account/strategy assumptions; not proof of identical data acquisition."""
    # Normalize int/float representations (e.g., tick 1 vs 1.0).
    data=dict(initial=initial,spec=spec,limits=limits,linear_fee_rate=linear_fee_rate,
              slippage_points=slippage_points,exit_latency_seconds=exit_latency_seconds,
              tick=tick,target=target,stop=stop,entry_latency_seconds=entry_latency_seconds,
              max_book_gap=max_book_gap)
    if event_calendar_id is not None:
        data["event_calendar_id"]=event_calendar_id
    def normalize(value):
        if isinstance(value,dict):
            return {k:normalize(v) for k,v in value.items()}
        if isinstance(value,(int,float)) and not isinstance(value,bool):
            return float(value)
        return value
    return hashlib.sha256(json.dumps(normalize(data),sort_keys=True,allow_nan=False).encode()).hexdigest()


class ForwardSupervisor:
    def __init__(self,paper,settings,*,max_book_gap=5):
        if not math.isfinite(max_book_gap) or not 0<max_book_gap<=5:
            raise ValueError("paper max book gap must be in (0,5]")
        self.paper=paper
        self.j=paper.j
        self.symbol=paper.symbol
        self.settings=dict(settings,max_book_gap=max_book_gap)
        self.config_id=None
        self.max_gap=max_book_gap
        self.session=None
        self.halt_reason=None
        self.last_book=None
        self.last_heartbeat=None
        self.attempted=set()
        self.prior=None
        self.prior_ended=False
        for e in self.j.replay(self.symbol,kinds=("paper_session_start","paper_session_end","paper_session_status","paper_supervisor_halt","risk")):
            p=e["payload"]
            if e["kind"]=="paper_session_start":
                self.prior=p
                self.prior_ended=False
            elif e["kind"]=="paper_session_end":
                self.prior_ended=True
                if p.get("halted") is True:
                    self.halt_reason=p.get("reason") or "prior session ended halted"
            elif e["kind"]=="paper_session_status" and p.get("state")=="halted":
                self.halt_reason=p.get("reason") or "prior supervisor heartbeat halted"
            elif e["kind"]=="paper_supervisor_halt":
                self.halt_reason=p["reason"]
            elif e["kind"]=="risk" and p.get("candidate_id"):
                self.attempted.add(p["candidate_id"])

    @property
    def active(self):
        return self.session is not None and self.halt_reason is None

    def _write(self,kind,now,**payload):
        self.j.append(self.symbol,kind,now,dict(payload,session_id=self.session,
                      execution_enabled=False),observed_ts=now)

    def start(self,now,*,historical_bootstrap=False):
        if self.session is not None:
            raise ValueError("session already started")
        self.config_id=configuration_id(self.paper,dict(self.settings,historical_bootstrap=historical_bootstrap))
        self.session=uuid.uuid4().hex
        comparable=experiment_id(initial=self.paper.initial,spec=self.paper.spec,
            limits=asdict(self.paper.limits),linear_fee_rate=self.paper.linear_fee_rate,
            slippage_points=self.paper.slippage_points,exit_latency_seconds=self.paper.exit_latency_seconds,
            event_calendar_id=self.settings.get("event_calendar_id"),
            **{k:self.settings[k] for k in ("tick","target","stop","entry_latency_seconds","max_book_gap")})
        self._write("paper_session_start",now,configuration_id=self.config_id,experiment_id=comparable,
                    execution_model=dict(spec=self.paper.spec,initial=self.paper.initial,
                        tick=self.settings["tick"],entry_latency_seconds=self.settings["entry_latency_seconds"],
                        exit_latency_seconds=self.paper.exit_latency_seconds),
                    max_book_gap=self.max_gap,daily_objective_points=self.paper.limits.daily_profit_points,prior_session=self.prior["session_id"] if self.prior else None,
                    prior_session_unclosed=bool(self.prior and not self.prior_ended),
                    recovered_open_position=bool(self.paper.position))
        if self.halt_reason is not None:
            return  # A durable halt is never cleared by restart.
        if self.paper.position is not None:
            self.halt("open paper position recovered without continuous quotes",now)
        elif self.prior and not self.prior_ended:
            self.halt("prior paper session ended without a durable shutdown",now)
        elif self.prior and self.prior.get("configuration_id")!=self.config_id:
            self.halt("paper configuration changed on existing ledger",now)
        elif not self.prior and self.paper.used:
            self.halt("legacy paper ledger configuration not verified",now)

    def halt(self,reason,now):
        if self.halt_reason is not None:
            return
        self.halt_reason=reason  # Fail closed even if journal write raises.
        p=self.paper.position
        self._write("paper_supervisor_halt",now,reason=reason,
                    unresolved_candidate_id=p["candidate_id"] if p else None)

    def reset(self,reason,now):
        self.last_book=None
        if self.paper.position is not None:
            self.halt("paper exposure at "+reason,now)

    def check_time(self,now):
        if self.last_book is not None:
            ts,obs=self.last_book
            if not (0<=now-ts<=self.max_gap and 0<=now-obs<=self.max_gap):
                self.reset("book silence or stale depth",now)
                raise ValueError("paper book continuity lost")

    def before_book(self,ts,now):
        self.check_time(now)
        if (not all(math.isfinite(v) for v in (ts,now)) or not 0<=now-ts<=self.max_gap
                or (self.last_book is not None and not 0<ts-self.last_book[0]<=self.max_gap)):
            self.reset("invalid or discontinuous book",now)
            raise ValueError("paper book continuity lost")

    def on_book(self,quote,now,book):
        self.last_book=(quote["ts"],now)
        if not self.active:
            return None
        if not isinstance(book,dict) or not {"buy","sell"}<=book.keys():
            self.halt("missing depth for paper exit",now)
            return None
        try:
            return self.paper.quote(quote,now,book=book)
        except Exception:
            self.halt("paper exit simulation failed",now)
            raise

    def can_queue(self,ident,now):
        return (self.active and self.last_book is not None
                and 0<=now-self.last_book[0]<=self.max_gap
                and 0<=now-self.last_book[1]<=self.max_gap
                and ident not in self.attempted and ident not in self.paper.used)

    def consider(self,candidate,quote,now,book):
        ident=f'{candidate["model"]}:{candidate["side"]}:{candidate["trigger_ts"]}'
        if (not self.can_queue(ident,now) or self.paper.position is not None
                or self.last_book!=(quote["ts"],now)):
            return None
        if not isinstance(book,dict) or not {"buy","sell"}<=book.keys():
            self.halt("missing depth for paper entry",now)
            return None
        self.attempted.add(ident)
        try:
            return self.paper.consider(candidate,quote,now,book=book)
        except Exception:
            self.halt("paper entry simulation failed",now)
            raise

    def heartbeat(self,now):
        if self.last_heartbeat is not None and now-self.last_heartbeat<10:
            return
        self._write("paper_session_status",now,
                    state="halted" if self.halt_reason else "observing" if self.last_book else "awaiting_book",
                    last_book_observed=self.last_book[1] if self.last_book else None,
                    open_position=bool(self.paper.position),reason=self.halt_reason)
        self.last_heartbeat=now

    def finish(self,now):
        if self.session is None:
            return
        if self.paper.position is not None:
            self.halt("paper exposure at session shutdown",now)
        self._write("paper_session_end",now,halted=bool(self.halt_reason),
                    open_position=bool(self.paper.position),reason=self.halt_reason)
        self.session=None


def session_summary(start,end,heartbeat,halt,now):
    if not start:
        return dict(status="not_supervised",execution_enabled=False)
    sid=start["payload"]["session_id"]
    hb=heartbeat if heartbeat and heartbeat["payload"]["session_id"]==sid else None
    ended=bool(end and end["payload"]["session_id"]==sid)
    age=now-hb["observed_ts"] if hb else None
    halt_evidence=halt or (end if end and end["payload"].get("halted") is True else None) or (heartbeat if heartbeat and heartbeat["payload"].get("state")=="halted" else None)
    status=("halted" if halt_evidence else "stopped" if ended else
            "heartbeat_stale" if age is not None and not 0<=age<=20 else
            hb["payload"]["state"] if hb else "awaiting_heartbeat")
    if not hb and not ended and not halt_evidence and not 0<=now-start["observed_ts"]<=20:
        status="heartbeat_stale"
    return dict(status=status,session_id=sid,started_at=start["observed_ts"],
                ended_at=end["observed_ts"] if ended else None,
                heartbeat_at=hb["observed_ts"] if hb else None,
                heartbeat_age_seconds=age,halt_reason=halt_evidence["payload"].get("reason") if halt_evidence else None,
                halt_at=halt_evidence["observed_ts"] if halt_evidence else None,
                prior_session_unclosed=start["payload"].get("prior_session_unclosed",False),
                execution_enabled=False,live_probability=None)


def forward_report(path,symbol,now=None):
    """Separate UTC day observations from closed-position outcomes, read-only."""
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True)) as db:
        db.execute("BEGIN")
        return forward_report_connection(db,symbol,now=now)


def forward_report_connection(db,symbol,now=None,through_seq=None):
    """Evaluate a fixed journal prefix in the caller's pinned read transaction."""
    now=time.time() if now is None else now
    last=db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE symbol=?",(symbol,)).fetchone()[0]
    if through_seq is None:
        through_seq=last
    if type(through_seq)!=int or not 0<=through_seq<=last:
        raise ValueError("invalid forward sequence bound")
    def events(kinds):
        for seq,kind,obs,raw in db.execute("SELECT seq,kind,observed_ts,payload FROM events WHERE symbol=? AND seq<=? AND kind IN ("+
                ",".join("?" for _ in kinds)+") ORDER BY seq",(symbol,through_seq,*kinds)):
            yield dict(seq=seq,kind=kind,observed_ts=obs,payload=json.loads(raw))
    quality=audit_connection(db,symbol,end_seq=through_seq)
    sessions=[]
    latest={}
    integrity_issues=[]
    seen_sessions=set()
    for e in events(SESSION_KINDS):
        kind=e["kind"]
        latest[kind]=e
        if kind=="paper_session_start":
            sid=e["payload"]["session_id"]
            if sid in seen_sessions:
                integrity_issues.append("duplicate_session_id")
            if sessions and sessions[-1]["end_seq"] is None:
                integrity_issues.append("prior_session_not_ended")
            seen_sessions.add(sid)
            sessions.append(dict(session_id=e["payload"]["session_id"],start_seq=e["seq"],
                                 end_seq=None,last_confirmed_seq=e["seq"],started_at=e["observed_ts"],
                                 daily_objective_points=e["payload"].get("daily_objective_points",10),
                                 experiment_id=e["payload"].get("experiment_id"),
                                 recovered_open_position=e["payload"].get("recovered_open_position"),
                                 prior_session_unclosed=e["payload"].get("prior_session_unclosed")))
        elif sessions and e["payload"]["session_id"]==sessions[-1]["session_id"] and sessions[-1]["end_seq"] is None:
            sessions[-1]["last_confirmed_seq"]=e["seq"]
            if kind=="paper_session_end":
                sessions[-1]["end_seq"]=e["seq"]
                sessions[-1]["ended_at"]=e["observed_ts"]
                sessions[-1]["clean_end"]=e["payload"].get("halted") is False and e["payload"].get("open_position") is False
        else:
            integrity_issues.append("orphan_or_post_end_session_event")
    position,closed,_=recover_paper_state(events(("paper_entry","paper_exit_pending","paper_partial_exit","paper_management","paper_exit")))
    if any("management" in p for p in closed+([position] if position else [])):
        raise ValueError("offline managed experiment is not a supervised forward ledger")
    days={}
    def day(t):
        d=datetime.fromtimestamp(t,timezone.utc).date().isoformat()
        return days.setdefault(d,dict(day=d,book_observations=0,entries=0,risk_denials=0,
                                     closed_trades=0,net_points=0.0,net_account_units=0.0))
    # For unfinished sessions only count books through a durable supervisor event.
    for s in sessions:
        for (obs,) in db.execute("SELECT observed_ts FROM events WHERE symbol=? AND kind='book' AND seq>? AND seq<=?",
                                 (symbol,s["start_seq"],s["end_seq"] or s["last_confirmed_seq"])):
            day(obs)["book_observations"]+=1
    outside_session=0
    ranges=[(s["start_seq"],s["end_seq"] or s["last_confirmed_seq"]) for s in sessions]
    for e in events(("paper_entry","risk","paper_exit","paper_partial_exit","paper_management","paper_exit_pending")):
        if not any(lo<e["seq"]<=hi for lo,hi in ranges):
            outside_session+=1
        if e["kind"] not in ("paper_entry","risk"):
            continue
        d=day(e["observed_ts"])
        if e["kind"]=="paper_entry":
            d["entries"]+=1
        elif e["payload"].get("allowed") is False:
            d["risk_denials"]+=1
    for p in closed:
        d=day(p["exit_ts"])
        d["closed_trades"]+=1
        d["net_points"]+=p["net_points"]
        d["net_account_units"]+=p["net"]
    state=session_summary(*(latest.get(k) for k in SESSION_KINDS),now)
    metrics=dict(closed_metrics(closed),**observed_day_metrics(list(days.values()),
                       sessions[0]["daily_objective_points"] if sessions else 10))
    return dict(symbol=symbol,supervisor=state,sessions=sessions,open_position=position,
                through_seq=through_seq,session_integrity_issues=sorted(set(integrity_issues)),
                audit=quality,qualification_metrics=metrics,paper_events_outside_confirmed_sessions=outside_session,
                daily_observations=sorted(days.values(),key=lambda d:d["day"]),
                performance=summarize_paper(closed,sessions[0]["daily_objective_points"] if sessions else 10),execution_enabled=False,
                live_probability=None,completeness_verified=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True)
    p.add_argument("--symbol",default="XAUTUSD")
    a=p.parse_args()
    try:
        r=forward_report(a.db,a.symbol)
        print(json.dumps(r,indent=2,allow_nan=False))
    except (ValueError,TypeError,KeyError,sqlite3.Error,OSError) as exc:
        p.error(str(exc))


if __name__=="__main__":
    main()
