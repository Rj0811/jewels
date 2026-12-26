"""Read-only research outcomes for discovery candidates, using absolute levels."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from statistics import mean
import json
import math
import sqlite3
import time

from signal_analytics import IST, HORIZON, MAX_GAP, _quote
from structure_discovery import MIN_RR, VERSION

COMPLETE = {"target","stop","timeout"}


def outcome(db,symbol,seq,received,p,now,cost,*,through_seq=None):
    bull = p["side"] == "BUY"
    stop,target = p["stop_reference"],p["target_reference"]
    last = received
    entry = entered = None
    mfe = mae = 0.0

    def result(status,reason=None,exit_price=None,exit_ts=None):
        net = (exit_price-entry)*(1 if bull else -1)-cost if exit_price is not None and entry is not None else None
        return dict(status=status,reason=reason,entry=entry,entry_ts=entered,
                    exit_price=exit_price,exit_ts=exit_ts,net_points=net,
                    mfe=mfe if entered is not None else None,mae=mae if entered is not None else None,
                    last_quote_ts=last if entered is not None else None,
                    excursion_complete=status in COMPLETE)

    for kind,ts,raw in db.execute(
        "SELECT kind,observed_ts,payload FROM events WHERE symbol=? AND seq>? "
        "AND kind IN ('book','quote','feed_reset')"+(" AND seq<=?" if through_seq is not None else "")+" ORDER BY seq",
        (symbol,seq,through_seq) if through_seq is not None else (symbol,seq)):
        if ts>now or ts>received+HORIZON+2*MAX_GAP:
            break
        if kind=="feed_reset":
            return result("censored","feed_reset")
        if ts==received and entered is None:
            continue
        if ts<=last:
            return result("censored","non_increasing_quote_time")
        if ts-last>MAX_GAP:
            return result("censored","quote_gap")
        q=_quote(kind,ts,json.loads(raw))
        if not q["bid"]:
            return result("censored","invalid_quote")
        last=ts
        if entered is None:
            entry=q["ask"] if bull else q["bid"]
            risk=entry-stop if bull else stop-entry
            reward=target-entry if bull else entry-target
            if risk<=0 or reward<=0 or (reward-cost)/(risk+cost)<MIN_RR:
                return result("invalid_entry","structural_levels_or_reward_risk_changed")
            entered=ts
        exit_price=q["bid"] if bull else q["ask"]
        move=(exit_price-entry)*(1 if bull else -1)
        mfe,mae=max(mfe,move),max(mae,-move)
        # A quote after the horizon is a timeout, not a late target/stop.
        if ts>entered+HORIZON:
            return result("timeout",exit_price=exit_price,exit_ts=ts)
        if (bull and exit_price<=stop) or (not bull and exit_price>=stop):
            return result("stop","structural_invalidation",exit_price,ts)
        if (bull and exit_price>=target) or (not bull and exit_price<=target):
            return result("target",exit_price=exit_price,exit_ts=ts)
        if ts>=entered+HORIZON:
            return result("timeout",exit_price=exit_price,exit_ts=ts)
    if now-last<=MAX_GAP and now<(entered or received)+HORIZON:
        return result("pending","awaiting_forward_quotes")
    return result("censored","insufficient_forward_quotes")


def summary(rows):
    counts=Counter(r["status"] for r in rows)
    complete=[r for r in rows if r["status"] in COMPLETE]
    return dict(total=len(rows),complete=len(complete),outcomes=dict(counts),
                mean_net_points=mean(r["net_points"] for r in complete) if complete else None,
                observed_target_rate=counts["target"]/len(complete) if complete else None)


def analyze(path,symbol,day=None,*,cost_points=0,now=None):
    now=time.time() if now is None else now
    if not math.isfinite(now) or now<=0 or not math.isfinite(cost_points) or cost_points<0:
        raise ValueError("invalid structure analytics settings")
    today=datetime.fromtimestamp(now,IST).date()
    day=today if day is None else date.fromisoformat(day)
    if day>today:
        raise ValueError("future date")
    start=datetime.combine(day,datetime.min.time(),IST).timestamp()
    end=start+86400
    rows=[]
    reasons=Counter()
    groups=defaultdict(list)
    zone_counts=Counter()
    latest=None
    scans=0
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        db.execute("BEGIN")
        events=db.execute("SELECT seq,kind,observed_ts,payload FROM events WHERE symbol=? AND kind IN "
                          "('structure_scan','structure_candidate') AND observed_ts>=? AND observed_ts<? "
                          "AND observed_ts<=? ORDER BY seq LIMIT 5001",(symbol,start,end,now)).fetchall()
        if len(events)>5000:
            raise ValueError("daily discovery event limit exceeded")
        for seq,kind,ts,raw in events:
            p=json.loads(raw)
            if p.get("version")!=VERSION:
                continue
            if kind=="structure_scan":
                scans+=1
                reasons.update(p["reasons"])
                zone_counts.update(p.get("zone_counts",{}))
                latest=p
            else:
                r=dict(p,recorded_ts=ts,**outcome(db,symbol,seq,ts,p,now,cost_points))
                rows.append(r)
                groups[p["model"]].append(r)
    return dict(date=day.isoformat(),timezone="IST",version=VERSION,as_of=now,cost_points=cost_points,
                scans=scans,rejection_reasons=dict(reasons),zone_observations=dict(zone_counts),
                latest_scan=latest,signals=rows,summary=summary(rows),models={k:summary(v) for k,v in groups.items()},
                horizon_seconds=HORIZON,execution_enabled=False,live_probability=None,completeness_verified=False)
