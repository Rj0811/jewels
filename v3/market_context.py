"""Causal discovery context, versioned independently of the discovery signal."""
from datetime import datetime, timezone
import math
from regime import classify
from production_status import finite

VERSION="market-context-v1"
FRAMES=("1m","5m","15m","1h")
BIASES={"bullish","bearish","unknown"}
REGIMES={"bullish_trend","bearish_trend","balanced","choppy","transition","unknown"}
VOLATILITIES={"normal","compression","expansion","unknown"}
SESSIONS=("00-08","08-13","13-21","21-24")
# Fixed UTC buckets; not local exchange opening hours or DST-adjusted sessions.
DEPTH_THRESHOLD=.20
SPREAD_TIGHT=2
SPREAD_NORMAL=5
MAX_AGE=5


def session(ts):
    h=datetime.fromtimestamp(ts,timezone.utc).hour
    return SESSIONS[0 if h<8 else 1 if h<13 else 2 if h<21 else 3]


def depth_state(v):
    return "unknown" if v is None else "bid_heavy" if v>=DEPTH_THRESHOLD else "ask_heavy" if v<=-DEPTH_THRESHOLD else "balanced"


def spread_state(v):
    return "unknown" if v is None else "tight" if v<=SPREAD_TIGHT+1e-8 else "normal" if v<=SPREAD_NORMAL+1e-8 else "wide"


def capture(one, now, biases, *, bid, ask, quote_ts, tick, depth_imbalance=None):
    # Caller supplies the closed contiguous suffix. classify independently
    # checks freshness and contiguity and leaves missing evidence unknown.
    if not finite(now) or now<=0 or not finite(tick) or tick<=0:
        raise ValueError("invalid context clock/tick")
    fresh=all(finite(v) for v in (bid,ask,quote_ts)) and 0<bid<=ask and 0<=now-quote_ts<=MAX_AGE
    imbalance=depth_imbalance if fresh and finite(depth_imbalance) and abs(depth_imbalance)<=1 else None
    spread=(ask-bid)/tick if fresh else None
    r=classify(one,now)
    frames={k:biases.get(k) if biases.get(k) in BIASES else "unknown" for k in FRAMES}
    return dict(version=VERSION,observed_ts=now,session_utc=session(now),biases=frames,
                regime=r["regime"],volatility=r["volatility"],depth_imbalance=imbalance,
                liquidity=depth_state(imbalance),spread_ticks=spread,spread=spread_state(spread))


def validate_context(ctx,ts):
    if (not isinstance(ctx,dict) or set(ctx)!={"version","observed_ts","session_utc","biases","regime","volatility",
            "depth_imbalance","liquidity","spread_ticks","spread"}
            or ctx["version"]!=VERSION or not finite(ctx["observed_ts"]) or ctx["observed_ts"]!=ts
            or ctx["session_utc"]!=session(ts) or set(ctx["biases"])!=set(FRAMES)
            or any(v not in BIASES for v in ctx["biases"].values())
            or ctx["regime"] not in REGIMES or ctx["volatility"] not in VOLATILITIES):
        raise ValueError("invalid market context")
    d,spread=ctx["depth_imbalance"],ctx["spread_ticks"]
    if ((d is not None and (not finite(d) or abs(d)>1)) or
            (spread is not None and (not finite(spread) or spread<0)) or
            (spread is None and d is not None) or ctx["liquidity"]!=depth_state(d) or ctx["spread"]!=spread_state(spread)):
        raise ValueError("inconsistent market context")
    return ctx


def candidate_context(p,ts):
    ctx=p.get("market_context")
    if ctx is None:
        # Legacy observations are explicitly unversioned. Do not backfill
        # withheld or missing features from later snapshots.
        return None
    validate_context(ctx,ts)
    if p.get("observed_ts")!=ts or p.get("biases")!=ctx["biases"] or p.get("session_utc")!=ctx["session_utc"]:
        raise ValueError("candidate context does not match decision")
    return ctx


def alignment(ctx,side,frames=("5m","15m","1h")):
    if ctx is None:return "unknown"
    votes=[ctx["biases"][f] for f in frames]
    if "unknown" in votes:return "unknown"
    direction="bullish" if side=="BUY" else "bearish"
    return "aligned" if all(v==direction for v in votes) else "opposed" if all(v!=direction for v in votes) else "mixed"


def groups(p,ctx):
    side=p["side"]
    model=p["model"] if p["model"] in ("liquidity_raid_reversal","consolidation_raid_reversal","structure_continuation","zone_flip_retest") else "other"
    return dict(model=model,side=side,session_utc=(ctx or {}).get("session_utc","unknown"),
                higher_bias=alignment(ctx,side,("15m","1h")),multi_frame_bias=alignment(ctx,side),
                regime=(ctx or {}).get("regime","unknown"),volatility=(ctx or {}).get("volatility","unknown"),
                liquidity=(ctx or {}).get("liquidity","unknown"),spread=(ctx or {}).get("spread","unknown"))


# Prespecified context filters, never parameter-searched or runtime strategy inputs.
POLICIES=("context_htf_aligned","context_all_higher_aligned","context_trend_aligned",
          "context_non_expansion","context_depth_aligned","context_spread_not_wide",
          "context_htf_and_depth_aligned",*(f"context_utc_{s.replace('-','_')}" for s in SESSIONS))


def features(p,ctx):
    if ctx is None:return {k:False for k in POLICIES}
    d="bullish" if p["side"]=="BUY" else "bearish"
    depth=ctx["liquidity"]==("bid_heavy" if p["side"]=="BUY" else "ask_heavy")
    htf=alignment(ctx,p["side"],("15m","1h"))=="aligned"
    return dict(context_htf_aligned=htf,context_all_higher_aligned=alignment(ctx,p["side"])=="aligned",
                context_trend_aligned=ctx["regime"]==d+"_trend",
                context_non_expansion=ctx["volatility"] in ("compression","normal"),
                context_depth_aligned=depth,context_spread_not_wide=ctx["spread"] in ("tight","normal"),
                context_htf_and_depth_aligned=htf and depth,
                **{f"context_utc_{s.replace('-','_')}":ctx["session_utc"]==s for s in SESSIONS})
