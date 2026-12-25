"""Versioned, context-sensitive evidence score; not a forecast or entry gate."""
import json
import math
from production_status import finite

VERSION="quality_v1"
WEIGHTS=dict(regime_fit=15,timeframe_alignment=20,orderflow_delta=20,stacked_imbalance=10,
             depth_alignment=15,spread_to_stop=10,trigger_recency=10)
FRAMES={"1m":60,"5m":300,"15m":900,"1h":3600}
MODELS={"trend_pullback_candidate","sweep_reversal","breakout_expansion_candidate"}
REGIMES={"bullish_trend","bearish_trend","balanced","transition","choppy"}
VOLS={"normal","compression","expansion"}


def clip(x):
    return min(1,max(0,x))


def absent(reason):
    return dict(version=VERSION,status="unavailable",reason=reason,score=None,
                components={},inputs=None,live_probability=None,execution_enabled=False)


def capture(snapshot):
    """Persist only compact causal inputs; no market outcomes or model estimates."""
    c=snapshot.get("candidate")
    if not c:return absent("no_candidate")
    try:
        t=snapshot["observed_ts"];side=c["side"];model=c["model"]
        market=snapshot["market"];e=snapshot["evidence"];flow=e["current"]
        liq=snapshot["liquidity"];reg=snapshot["regime"];ready=snapshot["readiness"]
        if (not finite(t) or t!=c["observed_ts"] or side not in ("BUY","SELL") or model not in MODELS
            or not all(ready.get(k) is True for k in ("profile_warmup","quote_fresh","trade_coverage","regime_ready",
                         "structure_ready","higher_structure_ready","evidence_ready","liquidity_fresh"))
            or market.get("quote_fresh") is not True or liq.get("fresh") is not True or e.get("ready") is not True):
            return absent("required_evidence_unavailable")
        # Closed and fresh frame evidence only, relative to the candidate snapshot.
        frames={};closes={}
        context=snapshot.get("intelligence_context") or {}
        for name,interval in FRAMES.items():
            f=context.get("timeframes",{}).get(name,{})
            close=f.get("last_close_ts");bias=f.get("bias")
            frames[name]=bias if (f.get("ready") is True and f.get("fresh") is True and
                finite(close) and close%interval==0 and 0<=t-close<interval and bias in ("bullish","bearish")) else None
            closes[name]=close if frames[name] is not None else None
        bid,ask=market["bid"],market["ask"]
        if not finite(bid) or not finite(ask) or not 0<bid<=ask:return absent("invalid_quote")
        stacks=flow["buy_stacks" if side=="BUY" else "sell_stacks"]
        opposing=flow["sell_stacks" if side=="BUY" else "buy_stacks"]
        if not isinstance(stacks,list) or not isinstance(opposing,list):return absent("invalid_stacks")
        inputs=dict(as_of_ts=t,model=model,side=side,trigger_ts=c["trigger_ts"],
                    regime=reg["regime"],volatility=reg["volatility"],frames=frames,frame_close_ts=closes,
                    delta_fraction=flow["delta_fraction"],depth_imbalance=liq["imbalance"],
                    aligned_stacks=len(stacks),opposing_stacks=len(opposing),spread=ask-bid,
                    entry_reference=c["entry_reference"],stop_reference=c["stop_reference"],
                    target_reference=c["target_reference"])
        return calculate(inputs)
    except (KeyError,TypeError,ValueError,AttributeError,ArithmeticError):
        return absent("required_evidence_unavailable")


def calculate(i):
    """Fixed coefficients, model-specific regime fit and side-aware evidence."""
    try:
        if not isinstance(i,dict) or set(i)!={"as_of_ts","model","side","trigger_ts","regime","volatility","frames","frame_close_ts",
                "delta_fraction","depth_imbalance","aligned_stacks","opposing_stacks","spread",
                "entry_reference","stop_reference","target_reference"}:raise ValueError
        t,trigger=i["as_of_ts"],i["trigger_ts"];side=i["side"];model=i["model"]
        if (not all(finite(v) for v in (t,trigger,i["delta_fraction"],i["depth_imbalance"],i["spread"],
                    i["entry_reference"],i["stop_reference"],i["target_reference"]))
            or not 0<trigger<=t or model not in MODELS or side not in ("BUY","SELL") or
            i["regime"] not in REGIMES or i["volatility"] not in VOLS or
            abs(i["delta_fraction"])>1 or abs(i["depth_imbalance"])>1 or i["spread"]<0 or
            min(i["entry_reference"],i["stop_reference"],i["target_reference"])<=0 or
            any(type(i[k])!=int or not 0<=i[k]<=100000 for k in ("aligned_stacks","opposing_stacks")) or
            not isinstance(i["frames"],dict) or set(i["frames"])!=set(FRAMES) or
            any(v not in (None,"bullish","bearish") for v in i["frames"].values()) or
            not isinstance(i["frame_close_ts"],dict) or set(i["frame_close_ts"])!=set(FRAMES)):raise ValueError
        for name,interval in FRAMES.items():
            close=i["frame_close_ts"][name]
            if i["frames"][name] is None:
                if close is not None:raise ValueError
            elif not finite(close) or close%interval or not 0<=t-close<interval:raise ValueError
        sign=1 if side=="BUY" else -1;direction="bullish" if sign==1 else "bearish"
        risk=sign*(i["entry_reference"]-i["stop_reference"])
        reward=sign*(i["target_reference"]-i["entry_reference"])
        if risk<=0 or reward<=0:raise ValueError
        # Core 1m/5m are required; optional higher frames never renormalize weights.
        if any(i["frames"][k] is None for k in ("1m","5m")):return absent("core_timeframes_unavailable")
        regime=i["regime"];vol=i["volatility"]
        match=(regime==direction+"_trend" if model=="trend_pullback_candidate" else
               regime=="balanced" if model=="sweep_reversal" else vol=="expansion" and regime in ("balanced",direction+"_trend"))
        parts=dict(regime_fit=float(match),timeframe_alignment=sum(v==direction for v in i["frames"].values())/4,
                   orderflow_delta=clip(sign*i["delta_fraction"]),
                   stacked_imbalance=clip((i["aligned_stacks"]-i["opposing_stacks"])/3),
                   depth_alignment=clip(sign*i["depth_imbalance"]),
                   spread_to_stop=clip(1-i["spread"]/risk),
                   trigger_recency=clip(1-(t-trigger)/300))
        components={k:round(parts[k]*weight,6) for k,weight in WEIGHTS.items()}
        return dict(version=VERSION,status="scored",reason=None,score=round(math.fsum(components.values()),6),
                    components=components,inputs=i,live_probability=None,execution_enabled=False)
    except (ValueError,TypeError,KeyError,ArithmeticError,AttributeError):
        return absent("invalid_score_inputs")


def verified(report,candidate):
    """Recompute a persisted score, reject mismatched identity or inconsistent values."""
    if not isinstance(report,dict) or report.get("version")!=VERSION:return absent("legacy_or_missing_score")
    if report.get("status")!="scored":
        reason=report.get("reason")
        return absent(reason) if isinstance(reason,str) and report==absent(reason) else absent("stored_score_unavailable")
    computed=calculate(report.get("inputs"))
    if computed["status"]!="scored" or computed!=report:return absent("inconsistent_score")
    i=computed["inputs"]
    if any(i[k]!=candidate.get(k) for k in ("model","side","trigger_ts","entry_reference","stop_reference","target_reference")) or i["as_of_ts"]!=candidate.get("observed_ts"):
        return absent("candidate_identity_mismatch")
    return computed


def recorded(db,symbol,seq,received,candidate):
    """Match the immediately following same-receipt intelligence record only."""
    nxt=db.execute("SELECT kind,observed_ts,payload FROM events WHERE symbol=? AND seq>? ORDER BY seq LIMIT 1",
                   (symbol,seq)).fetchone()
    if not nxt or nxt[0]!="intelligence" or nxt[1]!=received:return absent("matching_intelligence_unavailable")
    try:
        report=json.loads(nxt[2])
        if report.get("candidate")!=candidate:return absent("candidate_identity_mismatch")
        return verified(report.get("signal_quality"),candidate)
    except (TypeError,ValueError,AttributeError):
        return absent("matching_intelligence_unavailable")
