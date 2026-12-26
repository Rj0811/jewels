"""Matched-entry, fractional-unit research exits. No orders or account sizing."""
from collections import deque
from dataclasses import asdict
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING
import json
import math

from position_management import ExitPolicy, confirmed_swing
from production_status import finite
from regime import Bar
from signal_analytics import HORIZON, MAX_GAP, _quote
from structure_discovery import MIN_RR

BASELINE="fixed_baseline"
# Frozen before any outcomes. Preserve the structural target except capped runner.
POLICIES={
    BASELINE:(ExitPolicy(),0),
    "half_at_1r":(ExitPolicy(partial_at_r=1,partial_fraction=.5),0),
    "breakeven_at_1r":(ExitPolicy(break_even_at_r=1),0),
    "trail_1r_after_1r":(ExitPolicy(trail_at_r=1,trail_distance_r=1),0),
    "half_1r_breakeven":(ExitPolicy(partial_at_r=1,partial_fraction=.5,break_even_at_r=1),0),
    "half_1r_trail_runner_2r":(ExitPolicy(partial_at_r=1,partial_fraction=.5,trail_at_r=1,trail_distance_r=1),2),
    "confirmed_swing_after_1r":(ExitPolicy(confirmed_swing_at_r=1,swing_buffer_ticks=1),0),
}
PLAN={k:dict(policy=asdict(p),runner_cap_r=cap) for k,(p,cap) in POLICIES.items()}
COMPLETE={"target","stop","timeout"}


def parse_bar(ets,ts,p):
    if p["interval"]!=60:return None
    b=Bar(ets,*[float(p[k]) for k in ("open","high","low","close")])
    if (not all(finite(x) for x in (ets,ts,b.open,b.high,b.low,b.close)) or ets%60 or ets+60>ts
            or not 0<b.low<=min(b.open,b.close)<=max(b.open,b.close)<=b.high):
        raise ValueError("invalid causal exit candle")
    return b


def append_bar(bars,b):
    if b is None:return
    if bars and b.ts!=bars[-1].ts+60:bars.clear()
    bars.append(b)


def initial_bars(db,symbol,seq,received):
    last_reset=db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE symbol=? AND kind='feed_reset' AND seq<?",(symbol,seq)).fetchone()[0]
    rows=db.execute("SELECT exchange_ts,observed_ts,payload FROM events WHERE symbol=? AND kind='bar' AND seq>? AND seq<=? AND observed_ts<=? AND exchange_ts>=? ORDER BY seq DESC LIMIT 500",
                    (symbol,last_reset,seq,received,received-7200)).fetchall()
    bars=deque(maxlen=60)
    for ets,ts,raw in reversed(rows):append_bar(bars,parse_bar(ets,ts,json.loads(raw)))
    return bars


def round_stop(x,tick,sign):
    d=Decimal(str(tick))
    return float((Decimal(str(x))/d).to_integral_value(rounding=ROUND_FLOOR if sign==1 else ROUND_CEILING)*d)


def replay(db,symbol,seq,received,p,deadline,cost,tick,names,*,through_seq):
    """All arms enter identically. Use actual observed executable-side quotes.

    Unit fractions are hypothetical (no lot constraints, depth fill or latency).
    Costs are per full initial unit and prorated across legs. A stop ratchet can
    only affect a later quote; stop/final target/timeout beat scale-out.
    """
    if (not names or len(set(names))!=len(names) or any(k not in POLICIES for k in names)
            or BASELINE not in names or not finite(cost) or cost<0 or not finite(tick) or tick<=0
            or deadline!=received+HORIZON+2*MAX_GAP or through_seq<seq):
        raise ValueError("invalid matched exit replay settings")
    sign=1 if p["side"]=="BUY" else -1
    stop,target=p["stop_reference"],p["target_reference"]
    bars=initial_bars(db,symbol,seq,received) if "confirmed_swing_after_1r" in names else deque(maxlen=60)
    arms={};entry=entered=risk=None;last=received;last_event=received
    fault="insufficient_forward_quotes";swing_cache=None
    for ets,ts,kind,raw in db.execute("SELECT exchange_ts,observed_ts,kind,payload FROM events WHERE symbol=? AND seq>? AND seq<=? AND kind IN ('book','quote','feed_reset','bar') ORDER BY seq",
                                     (symbol,seq,through_seq)):
        if not finite(ts) or ts<last_event:raise ValueError("regressed exit source observation")
        if ts>deadline:break
        last_event=ts
        if kind=="feed_reset":fault="feed_reset";break
        if kind=="bar":
            if "confirmed_swing_after_1r" in names:append_bar(bars,parse_bar(ets,ts,json.loads(raw)))
            continue
        if ts==received and entered is None:continue
        if ts<=last:fault="non_increasing_quote_time";break
        if ts-last>MAX_GAP:fault="quote_gap";break
        q=_quote(kind,ts,json.loads(raw))
        if not q["bid"]:fault="invalid_quote";break
        last=ts
        if entered is None:
            entry=q["ask"] if sign==1 else q["bid"]
            risk=sign*(entry-stop)
            reward=sign*(target-entry)
            if risk<=0 or reward<=0 or (reward-cost)/(risk+cost)<MIN_RR:
                return {name:dict(status="invalid_entry",entry=entry,entry_ts=None,risk=None,exit_ts=None,net_r=None,
                                  giveback_r=None,partial=False,ratchets=0,reason="structural_levels_or_reward_risk_changed") for name in names}
            entered=ts
            for name in names:
                policy,cap=POLICIES[name]
                arms[name]=dict(stop=stop,target=entry+sign*min(reward,cap*risk) if cap else target,
                                remaining=1.,realized=0.,mfe=0.,peak=-cost/(risk+cost),partial=False,ratchets=0,result=None)
        price=q["bid"] if sign==1 else q["ask"]
        move=sign*(price-entry)
        for name,a in arms.items():
            if a["result"] is not None:continue
            policy,_=POLICIES[name]
            a["mfe"]=max(a["mfe"],move)
            value=(a["realized"]+a["remaining"]*move-cost)/(risk+cost)
            a["peak"]=max(a["peak"],value)
            terminal=("timeout" if ts>entered+HORIZON else "stop" if sign*(price-a["stop"])<=0
                      else "target" if sign*(price-a["target"])>=0 else "timeout" if ts>=entered+HORIZON else None)
            if terminal:
                a["result"]=dict(status=terminal,entry=entry,entry_ts=entered,risk=risk,
                    exit_ts=ts,net_r=value,giveback_r=max(0.,a["peak"]-value),partial=a["partial"],
                    ratchets=a["ratchets"],reason=terminal)
                continue
            if policy.partial_at_r and not a["partial"] and move>=policy.partial_at_r*risk:
                a["partial"]=True;a["realized"]+=policy.partial_fraction*move;a["remaining"]-=policy.partial_fraction
            choices=[a["stop"]]
            if policy.break_even_at_r and a["mfe"]>=policy.break_even_at_r*risk:choices.append(entry)
            if policy.trail_at_r and a["mfe"]>=policy.trail_at_r*risk:
                choices.append(entry+sign*(a["mfe"]-policy.trail_distance_r*risk))
            if policy.confirmed_swing_at_r and a["mfe"]>=policy.confirmed_swing_at_r*risk:
                swing=None
                if bars and 0<=ts-(bars[-1].ts+60)<60:
                    key=tuple(bars)
                    if swing_cache is None or swing_cache[0]!=key:
                        swing_cache=(key,confirmed_swing(bars,ts,p["side"],tick,policy.swing_buffer_ticks))
                    swing=swing_cache[1]
                if swing and swing["stop"]>0 and sign*(price-swing["stop"])>=tick:choices.append(swing["stop"])
            raw=max(choices) if sign==1 else min(choices)
            raw=min(raw,price-tick) if sign==1 else max(raw,price+tick)
            new=round_stop(raw,tick,sign)
            if new>0 and sign*(new-a["stop"])>1e-10:
                a["stop"]=new;a["ratchets"]+=1
        if all(a["result"] is not None for a in arms.values()):break
    return {name:arms[name]["result"] if name in arms and arms[name]["result"] is not None else
            dict(status="censored",entry=entry,entry_ts=entered,risk=risk,exit_ts=None,net_r=None,giveback_r=None,
                 partial=arms.get(name,{}).get("partial",False),ratchets=arms.get(name,{}).get("ratchets",0),reason=fault)
            for name in names}
