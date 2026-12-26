"""OHLC-only hypotheses, not the live order-flow strategy or executable signals."""
import math
from statistics import median
from regime import classify
from structure_discovery import zone_history,pools,raids,consolidation,crossed

VERSION="ohlcv-structure-v1"
MODELS=("liquidity_raid_reversal","consolidation_raid_reversal","structure_continuation",
        "zone_flip_retest","trend_pullback_proxy","breakout_expansion_proxy","htf_raid_fvg_proxy")
FRAMES={60:"1m",300:"5m",900:"15m",3600:"1h"}

def scan(frames,tick):
    one=list(frames.series[60])
    if len(one)<22:return [],"warming_up"
    now=one[-1].ts+60
    s=frames.result(60,now)
    direction=s["bias"]
    if direction not in ("bullish","bearish"):return [],"unknown_structure"
    events=[e for e in s["events"] if e.get("direction")==direction and e.get("displacement") is True and now-1800<=e["ts"]<now]
    if not events:return [],"no_recent_displaced_break"
    zones=[z for z in zone_history(one,s["events"]) if z["direction"]==direction and z["retest_ts"]==now and now-z["formed_ts"]<=1800]
    if not zones:return [],"no_fresh_zone_retest"
    results={FRAMES[i]:frames.result(i,now) for i in FRAMES}
    biases={k:v["bias"] for k,v in results.items()}
    levels=pools(results,one[0].ts,tick)
    bull=direction=="bullish"
    recent_raids=sorted((r for r in raids(one,levels) if now-1800<=r["ts"]<now and r["side"]==("low" if bull else "high")
                        and (r["scope"]!="1m" or r["kind"]=="equal_levels")),key=lambda r:r["ts"],reverse=True)
    regime=classify(one,now);previous=classify(one[:-1],now-60)
    vbase=median(b.volume for b in one[-21:-1])
    candidates={}
    for z in sorted(zones,key=lambda a:(a["formed_ts"],a["kind"]),reverse=True):
        prior=[e for e in events if e["ts"]<=z["formed_ts"]]
        if not prior:continue
        bos=any(e["kind"]=="BOS" for e in prior)
        raid=next((r for r in recent_raids if any(e["kind"]=="MSS_candidate" and r["ts"]<e["ts"] for e in prior)),None)
        models=[]
        if raid:models.append("consolidation_raid_reversal" if consolidation(one,raid["ts"]) else "liquidity_raid_reversal")
        if bos and biases["5m"]==direction:models.append("structure_continuation")
        if z["kind"] in ("IFVG","BPR","breaker"):models.append("zone_flip_retest")
        if bos and biases["5m"]==direction and regime["regime"]==direction+"_trend":models.append("trend_pullback_proxy")
        if previous["volatility"]=="compression" and regime["volatility"]=="expansion" and biases["5m"]==direction:models.append("breakout_expansion_proxy")
        if raid and z["kind"] in ("FVG","IFVG","BPR") and all(biases[k]==direction for k in ("5m","15m","1h")):models.append("htf_raid_fvg_proxy")
        for model in models:
            if model in candidates:continue
            use_raid=raid if model in ("liquidity_raid_reversal","consolidation_raid_reversal","htf_raid_fvg_proxy") else None
            extreme=z["low"] if bull else z["high"]
            if use_raid:extreme=(min if bull else max)(extreme,use_raid["extreme"])
            stop=(math.floor(extreme/tick+1e-8)-1)*tick if bull else (math.ceil(extreme/tick-1e-8)+1)*tick
            ref=one[-1].close
            if stop<=0 or not (stop<ref if bull else stop>ref):continue
            targets=[p for p in levels if p["side"]==("high" if bull else "low") and (p["price"]>ref if bull else p["price"]<ref)
                     and not any(crossed(b,p) for b in one if b.ts>=p["confirmed_ts"])]
            target=min(targets,key=lambda p:abs(p["price"]-ref))["price"] if targets else None
            candidates[model]=dict(version=VERSION,model=model,side="BUY" if bull else "SELL",trigger_ts=now,
                reference_close=ref,structural_stop=stop,structural_target=target,zone=z["kind"],
                setup=dict(zone_low=z["low"],zone_high=z["high"],formed_ts=z["formed_ts"],
                    break_ts=next(e["ts"] for e in reversed(prior) if e["kind"]=="MSS_candidate" and e["ts"]>use_raid["ts"]) if use_raid else prior[-1]["ts"],raid=use_raid),
                biases=biases,regime=regime["regime"],volatility=regime["volatility"],
                volume_ratio=one[-1].volume/vbase if vbase>0 else None,
                orderflow=None,executable=False)
    return list(candidates.values()),"candidate" if candidates else "no_qualified_setup"
