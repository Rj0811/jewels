"""Next-open OHLC reference fills, not order book or live execution simulation."""
import math

POLICIES={
    "structure_pool":dict(stop="structural",exit="pool",aligned=False),
    "structure_2r":dict(stop="structural",exit="2r",aligned=False),
    "fixed_2r":dict(stop="fixed",exit="2r",aligned=False),
    "structure_partial_trail":dict(stop="structural",exit="partial",aligned=False),
    "aligned_structure_2r":dict(stop="structural",exit="2r",aligned=True),
    "volume_structure_2r":dict(stop="structural",exit="2r",aligned=False,min_volume_ratio=1.25),
}
BASELINE="structure_pool"

def simulate(rows,index,candidate,policy,*,end,tick,cost,fixed_stop,horizon,selection_cost=None):
    """index points to the signal candle; all fill decisions start at next open."""
    selection_cost=cost if selection_cost is None else selection_cost
    trigger=candidate["trigger_ts"]
    def skipped(reason):return dict(status="skipped",reason=reason,trigger_ts=trigger)
    if trigger!=rows[index].ts+60:raise ValueError("noncausal candidate")
    if trigger+horizon*60>end:return skipped("partition_boundary")
    if index+1>=len(rows) or rows[index+1].ts!=trigger:return skipped("missing_next_open")
    side=candidate["side"];sign=1 if side=="BUY" else -1
    if policy["aligned"] and any(candidate["biases"][k]!=("bullish" if sign==1 else "bearish") for k in ("5m","15m","1h")):
        return skipped("higher_alignment")
    if policy.get("min_volume_ratio") is not None and (candidate.get("volume_ratio") is None or candidate["volume_ratio"]<policy["min_volume_ratio"]):
        return skipped("relative_volume_below_threshold")
    entry=rows[index+1].open
    stop=candidate["structural_stop"] if policy["stop"]=="structural" else entry-sign*fixed_stop
    risk=sign*(entry-stop)
    if not math.isfinite(risk) or risk<=0 or stop<=0:return skipped("invalid_next_open_risk")
    target=candidate["structural_target"] if policy["exit"]=="pool" else entry+sign*2*risk
    if target is None or target<=0 or sign*(target-entry)<=0:return skipped("invalid_or_missing_target")
    if policy["exit"]=="pool" and (sign*(target-entry)-selection_cost)/(risk+selection_cost)<2:
        return skipped("structural_net_rr_below_2")
    if policy["exit"]!="pool" and sign*(target-entry)<=selection_cost:return skipped("target_not_above_cost")
    partial=entry+sign*risk if policy["exit"]=="partial" else None
    remaining=1.;gross=0.;fills=[];mfe=mae=0.;ambiguous=0;last=trigger
    def fill(q,price,reason,ts):
        nonlocal gross,remaining
        gross+=q*sign*(price-entry);remaining-=q
        fills.append(dict(fraction=q,price=price,reason=reason,candle_open_ts=ts))
    def result(status,reason,exit_ts):
        complete=status=="complete"
        return dict(status=status,reason=reason,model=candidate["model"],side=side,trigger_ts=trigger,entry_ts=trigger,
            exit_ts=exit_ts,entry=entry,initial_stop=entry-sign*risk,target=target,risk_points=risk,
            initial_net_rr=(sign*(target-entry)-cost)/(risk+cost),
            net_points=gross-cost if complete else None,net_r=(gross-cost)/(risk+cost) if complete else None,
            observed_partial_gross_points=gross if not complete else None,remaining_fraction=remaining,
            fills=fills,ambiguous_candles=ambiguous,mfe_points=mfe,mae_points=mae,
            regime=candidate["regime"],volatility=candidate["volatility"],zone=candidate["zone"],
            biases=candidate["biases"],reference_close=candidate["reference_close"],volume_ratio=candidate.get("volume_ratio"),
            structural_stop=candidate["structural_stop"],structural_target=candidate["structural_target"],
            setup=candidate.get("setup"))
    for j in range(index+1,index+1+horizon):
        expected=trigger+(j-index-1)*60
        if j>=len(rows) or rows[j].ts!=expected:
            return result("censored","missing_candle_or_data_end",expected)
        b=rows[j];last=b.ts+60
        favorable=b.high if sign==1 else b.low
        adverse=b.low if sign==1 else b.high
        # Opening gaps are observable at the open and take priority.
        if sign*(b.open-stop)<=0:
            fill(remaining,b.open,"stop_open",b.ts);return result("complete","stop",last)
        if sign*(b.open-target)>=0:
            if partial is not None and remaining==1:
                fill(.5,partial,"partial",b.ts)
            fill(remaining,target,"target",b.ts);return result("complete","target",last)
        if partial is not None and remaining==1 and sign*(b.open-partial)>=0:
            fill(.5,partial,"partial_open",b.ts)
        # OHLC cannot establish intrabar order. Stop-first whenever a stop
        # and any profit level are both touched; no same-bar trailing.
        hits_stop=sign*(adverse-stop)<=0
        hits_target=sign*(favorable-target)>=0
        hits_partial=partial is not None and remaining==1 and sign*(favorable-partial)>=0
        if hits_stop:
            if hits_target or hits_partial:ambiguous+=1
            fill(remaining,stop,"stop",b.ts);return result("complete","stop",last)
        if hits_partial:fill(.5,partial,"partial",b.ts)
        if hits_target:
            fill(remaining,target,"target",b.ts);return result("complete","target",last)
        # Only fully held candle ranges contribute to excursions. Terminal
        # candle high/low might occur after exit and are intentionally omitted.
        mfe=max(mfe,sign*(favorable-entry));mae=max(mae,-sign*(adverse-entry))
        if partial is not None and remaining<1:
            candidate_stop=b.low-tick if sign==1 else b.high+tick
            stop=max(stop,entry,candidate_stop) if sign==1 else min(stop,entry,candidate_stop)
    fill(remaining,rows[index+horizon].close,"timeout",rows[index+horizon].ts)
    return result("complete","timeout",last)
