"""Offline-only alternatives; never passed to the runtime strategy selector."""
import math
from strategy import _evaluate

ABLATIONS={
    "no_orderflow_confirmation":"Remove directional delta/stack confirmation; retain absorption for sweep reversals.",
    "no_liquidity_confirmation":"Remove directional depth imbalance confirmation; retain fresh depth and quote checks.",
    "no_higher_alignment":"Remove higher-timeframe directional agreement; retain ready higher structure and a lower-timeframe aligned break.",
    "no_auction_location":"Remove entry-location condition; retain valid auction value area and other setup rules.",
}
BASELINES={
    "structure_break_baseline":"Follow the latest recent lower-timeframe break aligned with its structure bias.",
    "regime_trend_baseline":"Follow a classified bullish/bearish trend once per closed one-minute bar.",
}
POLICIES={"full":"Unmodified deterministic research strategy.",**ABLATIONS,**BASELINES}


def compare(*,higher_structure,regime_bar_ts,**args):
    """Single causal snapshot. Missing shared evidence never permits an ablation."""
    result={name:None for name in (*ABLATIONS,*BASELINES)}
    try:
        q=args["quote"]
        now=args["now"]
        bid,ask,ts=(q[k] for k in ("bid","ask","ts"))
        target,stop=args.get("target",10.0),args.get("stop",5.0)
        cost,max_spread=args.get("cost_points",0.0),args.get("max_spread",1.0)
        max_age=args.get("max_event_age",300)
        s,e,l,a,r,f=(args[k] for k in ("structure","evidence","liquidity","auction","regime","flow"))
        val,vah=a["val"],a["vah"]
        # Even deliberately omitted directional conditions must have real underlying data.
        vals=(now,bid,ask,ts,target,stop,cost,max_spread,max_age,val,vah,f["delta_fraction"],l["imbalance"])
        if (not all(math.isfinite(x) for x in vals)
                or not 0<bid<=ask or not 0<=now-ts<=5 or ask-bid>max_spread
                or not 0<val<=vah or min(target,stop,max_spread,max_age)<=0 or cost<0
                or (target-cost)/(stop+cost)<2
                or not s["ready"] or not higher_structure["ready"] or not e["ready"] or not l["fresh"]
                or r["regime"]=="unknown"
                or not isinstance(f["buy_stacks"],list) or not isinstance(f["sell_stacks"],list)):
            return result
        for name in ABLATIONS:
            result[name]=_evaluate(**args,omit=name)["candidate"]

        def candidate(model,direction,trigger):
            sign=1 if direction=="bullish" else -1
            entry=ask if sign==1 else bid
            return dict(model=model,side="BUY" if sign==1 else "SELL",entry_reference=entry,
                        target_reference=entry+sign*target,stop_reference=entry-sign*stop,
                        trigger_ts=trigger,executable=False)
        breaks=[b for b in s["events"] if b["kind"] in ("BOS","MSS_candidate","initial_break")
                and 0<=now-b["ts"]<=max_age]
        if breaks and s["bias"] in ("bullish","bearish") and breaks[-1]["direction"]==s["bias"]:
            result["structure_break_baseline"]=candidate("structure_break_baseline",s["bias"],breaks[-1]["ts"])
        if r["regime"] in ("bullish_trend","bearish_trend") and regime_bar_ts is not None:
            close=regime_bar_ts+60
            if 0<=now-close<60:
                result["regime_trend_baseline"]=candidate("regime_trend_baseline",r["regime"].split("_")[0],close)
        for c in result.values():
            if c is not None:
                c["observed_ts"]=now
        return result
    except (KeyError,TypeError,ValueError,OverflowError):
        return {name:None for name in result}
