"""Depth-aware matched discovery exits, snapshot simulation only."""
from collections import deque
from decimal import Decimal, ROUND_FLOOR
import json
import math

from clock import market_time
from discovery_exit_replay import (BASELINE,POLICIES,COMPLETE,initial_bars,append_bar,parse_bar,round_stop)
from fills import simulate_fill
from position_management import confirmed_swing
from production_status import finite
from signal_analytics import HORIZON,MAX_GAP

KEYS={"quantity","quantity_step","min_quantity","taker_rate","stress_taker_rate","additional_cost_points",
      "entry_latency_seconds","exit_latency_seconds","max_gap_seconds",
      "verified_linear_quote_settlement","verified_book_quantity_units","verified_quantity_step"}
STATES=COMPLETE|{"entry_unfilled","entry_rejected","censored","exit_unfilled"}


def dec(v):return Decimal(str(v))


def validate_plan(p):
    if not isinstance(p,dict) or set(p)!=KEYS:raise ValueError("explicit depth research plan required")
    if any(p[k] is not True for k in ("verified_linear_quote_settlement","verified_book_quantity_units","verified_quantity_step")):
        raise ValueError("verify contract settlement, book units and quantity step before research")
    if (any(not finite(p[k]) or not 0<p[k]<=1e9 for k in ("quantity","quantity_step","min_quantity"))
            or dec(p["quantity"])%dec(p["quantity_step"]) or dec(p["min_quantity"])%dec(p["quantity_step"])
            or p["quantity"]<p["min_quantity"]
            or not all(finite(p[k]) and 0<=p[k]<1 for k in ("taker_rate","stress_taker_rate"))
            or p["stress_taker_rate"]<p["taker_rate"] or not finite(p["additional_cost_points"]) or p["additional_cost_points"]<0
            or not finite(p["max_gap_seconds"]) or not 0<p["max_gap_seconds"]<=MAX_GAP
            or not all(finite(p[k]) and 0<=p[k]<p["max_gap_seconds"] for k in ("entry_latency_seconds","exit_latency_seconds"))):
        raise ValueError("invalid depth research settings")
    return dict(p)


def book_values(book,tick,step):
    # Reuse the exact snapshot fill validator; reject off-tick/off-step book
    # levels instead of manufacturing executable price or quantity increments.
    for rows in (book["buy"],book["sell"]):
        for r in rows:
            price,qty=dec(r["price"]),dec(r["size"])
            if not price.is_finite() or not qty.is_finite() or price%dec(tick) or qty%step:
                raise ValueError("off-grid depth")
    # Validate both sides even if there is no outstanding order on this book.
    simulate_fill("BUY",step,book["buy"],book["sell"])
    return max(float(r["price"]) for r in book["buy"] if dec(r["size"])>0),min(float(r["price"]) for r in book["sell"] if dec(r["size"])>0)


def fill(book,side,qty):
    r=simulate_fill(side,qty,book["buy"],book["sell"])
    return dec(r["filled"]),float(r["average_price"]) if r["average_price"] is not None else None


def replay(db,symbol,seq,received,p,deadline,tick,selected,plan,*,through_seq):
    """Entry preflight at first eligible book; separate counterfactual exit arms.

    At most one order fill per arm per fresh snapshot. Entry remainder is
    canceled; terminal exit remainder stays latched until a later book.
    No cross-arm capacity competition or actual liquidity replenishment claim.
    """
    plan=validate_plan(plan)
    if (selected not in POLICIES or selected==BASELINE or not finite(tick) or tick<=0
            or deadline!=received+HORIZON+2*MAX_GAP or through_seq<seq or p["side"] not in ("BUY","SELL")):
        raise ValueError("invalid depth replay contract")
    names=(BASELINE,selected);qty=dec(plan["quantity"]);step=dec(plan["quantity_step"]);minimum=dec(plan["min_quantity"])
    sign=1 if p["side"]=="BUY" else -1;side=p["side"];exit_side="SELL" if sign==1 else "BUY"
    stop,target=p["stop_reference"],p["target_reference"];rate=plan["taker_rate"];stress=plan["stress_taker_rate"];extra=plan["additional_cost_points"]
    gap=plan["max_gap_seconds"];entry_ready=received+plan["entry_latency_seconds"]
    bars=initial_bars(db,symbol,seq,received) if selected=="confirmed_swing_after_1r" else deque(maxlen=60)
    last=received;last_event=received;last_exchange=last_source=None;entry=entered=risk=entry_slip=None;filled=Decimal(0)
    arms={};reason="insufficient_forward_books";entry_status="censored";swing_cache=None

    def result(a,status,why):
        closed=filled-a["remaining"];complete=status in COMPLETE
        return dict(status=status,reason=why,requested_quantity=float(qty),entry_quantity=float(filled),
                    remaining_quantity=float(a["remaining"]),entry=entry,entry_ts=entered,
                    risk_denom=risk,exit_ts=a["last_fill_ts"] if complete else None,
                    entry_slippage_points=entry_slip,exit_slippage_points=a["slippage"]/float(qty) if closed else None,
                    net_points_requested=a["net"]/float(qty) if complete else None,
                    stressed_points_requested=a["stress"]/float(qty) if complete else None,
                    realized_net_points_requested=a["net"]/float(qty) if closed else None,
                    net_r=a["net"]/float(qty)/risk if complete else None,
                    stressed_r=a["stress"]/float(qty)/risk if complete else None,
                    partial_lot_compatible=a["partial_compatible"],scale_out_filled=float(a["partial_filled"]),
                    fill_count=a["fill_count"],partial_fill_count=a["partial_fill_count"],
                    terminal_trigger_ts=a["terminal_ts"],max_exit_delay_seconds=a["max_delay"] if closed else None)

    for ets,ts,kind,raw in db.execute("SELECT exchange_ts,observed_ts,kind,payload FROM events WHERE symbol=? AND seq>? AND seq<=? AND kind IN ('book','quote','feed_reset','bar') ORDER BY seq",
                                     (symbol,seq,through_seq)):
        if not finite(ts) or ts<last_event:raise ValueError("regressed depth observation")
        if ts>deadline:break
        last_event=ts
        if kind=="feed_reset":reason="feed_reset";break
        if kind=="bar":
            if selected=="confirmed_swing_after_1r":append_bar(bars,parse_bar(ets,ts,json.loads(raw)))
            continue
        if ts==received and entered is None:continue
        if kind!="book":reason="quote_without_depth";break
        if (not finite(ets) or ts<=last or ts-last>gap or not 0<=ts-ets<=gap
                or (last_exchange is not None and not 0<ets-last_exchange<=gap)):
            reason="book_gap_or_regression";break
        try:
            book=json.loads(raw);source=book.get("source_exchange_ts",ets)
            if (not finite(source) or market_time(source,ts)["effective_ts"]!=ets
                    or (last_source is not None and not 0<source-last_source<=gap)):
                raise ValueError("invalid exchange source clock")
            bid,ask=book_values(book,tick,step)
        except (ValueError,KeyError,TypeError,ArithmeticError,AttributeError):
            reason="invalid_book";break
        last,last_exchange,last_source=ts,ets,source
        if entered is None:
            if ts-received>gap:reason="entry_expired";entry_status="entry_unfilled";break
            if ets<=received or ets<entry_ready:continue
            amount,px=fill(book,side,qty)
            if amount<minimum or px is None:
                reason="insufficient_entry_depth";entry_status="entry_unfilled";break
            original_r=sign*(px-stop);reward=sign*(target-px)
            stop_cost=(px+stop)*rate+extra;target_cost=(px+target)*rate+extra
            if original_r<=0 or reward<=0 or (reward-target_cost)/(original_r+stop_cost)<2:
                reason="depth_adjusted_reward_risk_failed";entry_status="entry_rejected";break
            # This is a modeled preflight and same-snapshot fill, not a sent order.
            filled=amount;entry=px;entered=ts;risk=original_r+stop_cost
            entry_slip=abs(px-(ask if sign==1 else bid))
            for name in names:
                policy,cap=POLICIES[name]
                partial=(filled*dec(policy.partial_fraction)/step).to_integral_value(rounding=ROUND_FLOOR)*step
                compatible=not policy.partial_fraction or partial>=minimum and filled-partial>=minimum
                arms[name]=dict(remaining=filled,stop=stop,target=entry+sign*min(reward,cap*original_r) if cap else target,
                        mfe=0.,partial_remaining=partial if compatible else Decimal(0),partial_filled=Decimal(0),
                        partial_compatible=bool(compatible),partial_ready=None,partial_ts=None,
                        terminal=None,terminal_ready=None,terminal_ts=None,net=0.,stress=0.,slippage=0.,
                        fill_count=0,partial_fill_count=0,max_delay=0.,last_fill_ts=None,result=None)
        price=bid if sign==1 else ask;move=sign*(price-entry);original_r=abs(entry-stop)
        for name,a in arms.items():
            if a["result"] is not None:continue
            policy,_=POLICIES[name];a["mfe"]=max(a["mfe"],move)
            terminal=("timeout" if ts>entered+HORIZON else "stop" if sign*(price-a["stop"])<=0 else
                      "target" if sign*(price-a["target"])>=0 else "timeout" if ts>=entered+HORIZON else None)
            if terminal and a["terminal"] is None:
                a.update(terminal=terminal,terminal_ts=ts,terminal_ready=ts+plan["exit_latency_seconds"])
            request=Decimal(0);is_partial=False;trigger=None
            if a["terminal"] is not None:
                if ts>a["terminal_ts"] and ets>=a["terminal_ready"]:
                    request=a["remaining"];trigger=a["terminal_ts"]
            elif a["partial_remaining"]>0:
                if a["partial_ready"] is None and move>=policy.partial_at_r*original_r:
                    a.update(partial_ready=ts+plan["exit_latency_seconds"],partial_ts=ts)
                elif a["partial_ready"] is not None and ts>a["partial_ts"] and ets>=a["partial_ready"]:
                    request=a["partial_remaining"];trigger=a["partial_ts"];is_partial=True
            # An actual sub-minimum remainder is unresolved rather than assumed closable.
            if request>=minimum:
                amount,px=fill(book,exit_side,request)
                if amount:
                    gross=sign*(px-entry)
                    a["net"]+=float(amount)*(gross-(entry+px)*rate-extra)
                    a["stress"]+=float(amount)*(gross-(entry+px)*stress-extra)
                    a["slippage"]+=float(amount)*abs(px-price)
                    a["remaining"]-=amount;a["last_fill_ts"]=ts;a["fill_count"]+=1
                    a["partial_fill_count"]+=amount<request
                    a["max_delay"]=max(a["max_delay"],ts-trigger)
                    if is_partial:a["partial_remaining"]-=amount;a["partial_filled"]+=amount
                    if not a["remaining"]:
                        a["result"]=result(a,a["terminal"],None);continue
            if a["terminal"] is not None:continue
            choices=[a["stop"]]
            if policy.break_even_at_r and a["mfe"]>=policy.break_even_at_r*original_r:choices.append(entry)
            if policy.trail_at_r and a["mfe"]>=policy.trail_at_r*original_r:choices.append(entry+sign*(a["mfe"]-policy.trail_distance_r*original_r))
            if policy.confirmed_swing_at_r and a["mfe"]>=policy.confirmed_swing_at_r*original_r and bars and 0<=ts-(bars[-1].ts+60)<60:
                key=tuple(bars)
                if swing_cache is None or swing_cache[0]!=key:swing_cache=(key,confirmed_swing(bars,ts,side,tick,policy.swing_buffer_ticks))
                swing=swing_cache[1]
                if swing and swing["stop"]>0 and sign*(price-swing["stop"])>=tick:choices.append(swing["stop"])
            new=round_stop(min(max(choices),price-tick) if sign==1 else max(min(choices),price+tick),tick,sign)
            if new>0 and sign*(new-a["stop"])>1e-10:a["stop"]=new
        if all(a["result"] is not None for a in arms.values()):break
    if not arms:
        return {name:dict(status=entry_status,reason=reason,requested_quantity=float(qty),entry_quantity=0.,remaining_quantity=0.,
                    entry=None,entry_ts=None,risk_denom=None,exit_ts=None,entry_slippage_points=None,exit_slippage_points=None,
                    net_points_requested=None,stressed_points_requested=None,realized_net_points_requested=None,net_r=None,stressed_r=None,
                    partial_lot_compatible=None,scale_out_filled=0.,fill_count=0,partial_fill_count=0,
                    terminal_trigger_ts=None,max_exit_delay_seconds=None) for name in names}
    return {name:a["result"] if a["result"] is not None else result(a,"exit_unfilled" if a["terminal"] else "censored",reason)
            for name,a in arms.items()}
