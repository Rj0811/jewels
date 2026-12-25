"""Fail-closed research candidate selection. Never submits orders."""
import math

def evaluate(*, now, quote, regime, structure, flow, evidence, auction,
             liquidity, previous_regime=None, alignment="unknown",
             target=10.0, stop=5.0, max_spread=1.0, max_event_age=300, cost_points=0.0):
    return _evaluate(now=now,quote=quote,regime=regime,structure=structure,flow=flow,
        evidence=evidence,auction=auction,liquidity=liquidity,previous_regime=previous_regime,
        alignment=alignment,target=target,stop=stop,max_spread=max_spread,
        max_event_age=max_event_age,cost_points=cost_points)


def _evaluate(*, now, quote, regime, structure, flow, evidence, auction,
              liquidity, previous_regime=None, alignment="unknown",
              target=10.0, stop=5.0, max_spread=1.0, max_event_age=300, cost_points=0.0,
              omit=None, min_delta_fraction=.2, min_depth_imbalance=0, min_stack_count=1):
    out={"decision":"WAIT","candidate":None,"probability":None,"reasons":[]}
    def wait(reason):
        out["reasons"].append(reason)
        return out
    if not all(math.isfinite(x) and x>0 for x in (target,stop,max_spread,max_event_age)):
        raise ValueError("invalid configuration")
    if not math.isfinite(cost_points) or cost_points<0:
        raise ValueError("invalid cost")
    if (not all(math.isfinite(v) and 0<=v<=1 for v in (min_delta_fraction,min_depth_imbalance))
            or type(min_stack_count)!=int or min_stack_count<1):
        raise ValueError("invalid research confirmation thresholds")
    try:
        bid,ask,ts=(quote[k] for k in ("bid","ask","ts"))
        if not all(math.isfinite(x) for x in (now,bid,ask,ts)) or not 0<bid<=ask or not 0<=now-ts<=5 or ask-bid>max_spread:
            return wait("invalid, stale or wide quote")
        if not structure["ready"] or not evidence["ready"] or not liquidity["fresh"]:
            return wait("incomplete evidence")
        if regime["regime"] in ("unknown","choppy","transition"):
            return wait("ineligible regime")
        if omit=="no_higher_alignment":
            alignment=structure["bias"]
        if alignment not in ("bullish","bearish"):
            return wait("no directional alignment")
        side="BUY" if alignment=="bullish" else "SELL"
        sign=1 if side=="BUY" else -1
        if structure["bias"]!=alignment:
            return wait("structure disagreement")
        delta=flow["delta_fraction"]
        depth=liquidity["imbalance"]
        if delta is None or depth is None or not all(math.isfinite(x) for x in (delta,depth)):
            return wait("order flow or depth disagreement")
        if (omit!="no_orderflow_confirmation" and sign*delta<min_delta_fraction) or (omit!="no_liquidity_confirmation" and sign*depth<min_depth_imbalance):
            return wait("order flow or depth disagreement")
        stacks=flow["buy_stacks" if sign==1 else "sell_stacks"]
        if omit!="no_orderflow_confirmation" and (not stacks or (min_stack_count>1 and len(stacks)<min_stack_count)):
            return wait("no stacked imbalance")
        events=[e for e in structure["events"] if 0<=now-e["ts"]<=max_event_age]
        breaks=[e for e in events if e["kind"] in ("BOS","MSS_candidate","initial_break")]
        if not breaks or breaks[-1].get("direction")!=alignment:
            return wait("no recent aligned break")
        trigger=breaks[-1]
        entry=ask if sign==1 else bid
        val,vah=auction["val"],auction["vah"]
        if val is None or vah is None or not all(math.isfinite(x) for x in (val,vah)) or not 0<val<=vah:
            return wait("invalid auction context")
        sweep_side="low" if sign==1 else "high"
        sweeps=[e for e in events if e["kind"]=="sweep_candidate" and e["side"]==sweep_side and e["ts"]<trigger["ts"]]
        model=None
        if regime["regime"]=="balanced" and sweeps and evidence["absorption_candidate"]==("buyer" if sign==1 else "seller") and (omit=="no_auction_location" or (entry<=val if sign==1 else entry>=vah)):
            model="sweep_reversal"
        elif regime["regime"]==alignment+"_trend" and trigger["kind"]=="BOS" and (omit=="no_auction_location" or val<=entry<=vah):
            model="trend_pullback_candidate"
        elif previous_regime and previous_regime.get("volatility")=="compression" and regime["volatility"]=="expansion" and trigger.get("displacement") is True and (omit=="no_auction_location" or (entry>vah if sign==1 else entry<val)):
            model="breakout_expansion_candidate"
        if model is None:
            return wait("no complete setup")
        if (target-cost_points)/(stop+cost_points)<2:
            return wait("net reward risk below minimum")
        out["candidate"]={"model":model,"side":side,"entry_reference":entry,
                          "target_reference":entry+sign*target,"stop_reference":entry-sign*stop,
                          "trigger_ts":trigger["ts"],"executable":False}
        out["reasons"].append("research candidate only; freshness, path and cost validation pending")
        return out
    except (KeyError,TypeError,ValueError,OverflowError):
        return wait("malformed evidence")
