"""Versioned, causal market-structure hypotheses. Never an execution input."""
from collections import defaultdict
from datetime import datetime, timezone
from statistics import median
import math

from regime import Bar
from structure import structure
from market_context import capture as capture_context

VERSION = "structure-discovery-v1"
MIN_RR = 2.0


def closed_suffix(bars, interval, now):
    """Only the contiguous suffix; never bridge a missing candle."""
    result = []
    for b in bars:
        if b.ts + interval > now:
            continue
        if not all(math.isfinite(x) for x in (b.ts,b.open,b.high,b.low,b.close)) or b.ts % interval or not 0 < b.low <= min(b.open,b.close) <= max(b.open,b.close) <= b.high:
            raise ValueError("invalid discovery bar")
        if result and b.ts <= result[-1].ts:
            raise ValueError("unordered discovery bars")
        if result and b.ts != result[-1].ts + interval:
            result = []
        result.append(b)
    return result


def aggregate(bars, interval, higher, now):
    if interval <= 0 or higher <= interval or higher % interval:
        raise ValueError("invalid aggregation intervals")
    buckets = defaultdict(list)
    for b in closed_suffix(bars, interval, now):
        buckets[int(b.ts // higher) * higher].append(b)
    return closed_suffix([
        Bar(t, xs[0].open, max(b.high for b in xs), min(b.low for b in xs), xs[-1].close)
        for t,xs in sorted(buckets.items())
        if t+higher <= now and [b.ts for b in xs] == list(range(t,t+higher,interval))
    ], higher, now)


def displaced(bars, i):
    bodies = [abs(b.close-b.open) for b in bars[max(0,i-20):i]]
    return len(bodies) >= 10 and median(bodies) > 0 and abs(bars[i].close-bars[i].open) >= 1.5*median(bodies)


def zone_history(bars, events, interval=60):
    """OHLC proxies: FVG, inverse FVG, overlap (BPR), OB and breaker.
    A zone cannot be retested or flipped on its formation candle.
    Only the first qualifying retest is recorded.
    """
    zones = []
    breaks = {e["ts"]:e for e in events if e["kind"] in ("BOS","MSS_candidate","initial_break") and e["displacement"] is True}

    def add(kind, direction, low, high, ts):
        if low < high:
            zones.append(dict(kind=kind,direction=direction,low=low,high=high,formed_ts=ts,retest_ts=None,active=True))

    for i,b in enumerate(bars):
        ts = b.ts+interval
        old = [z for z in zones if z["active"]]
        for z in old:
            bull = z["direction"] == "bullish"
            invalid = b.close < z["low"] if bull else b.close > z["high"]
            if invalid:
                z["active"] = False
                z["invalidated_ts"] = ts
                flipped = {"FVG":"IFVG","OB":"breaker"}.get(z["kind"])
                if flipped:
                    add(flipped,"bearish" if bull else "bullish",z["low"],z["high"],ts)
            elif z["retest_ts"] is None and b.low <= z["high"] and b.high >= z["low"]:
                mid = (z["low"]+z["high"])/2
                if (bull and b.close > max(mid,b.open)) or (not bull and b.close < min(mid,b.open)):
                    z["retest_ts"] = ts
        if i >= 2 and displaced(bars,i-1):
            a,m = bars[i-2],bars[i-1]
            gap = None
            if b.low > a.high and m.close > m.open:
                gap = ("bullish",a.high,b.low)
            elif b.high < a.low and m.close < m.open:
                gap = ("bearish",b.high,a.low)
            if gap:
                direction,lo,hi = gap
                # Overlap with a previously established opposing gap, including
                # one just invalidated by this displacement. No future bars.
                for z in zones[:]:
                    if z["kind"] == "FVG" and z["direction"] != direction and (z["active"] or ts-z.get("invalidated_ts",0)<=2*interval):
                        add("BPR",direction,max(lo,z["low"]),min(hi,z["high"]),ts)
                add("FVG",direction,lo,hi,ts)
        event = breaks.get(ts)
        if event:
            bull = event["direction"] == "bullish"
            for prior in reversed(bars[max(0,i-6):i]):
                if (bull and prior.close < prior.open) or (not bull and prior.close > prior.open):
                    add("OB",event["direction"],prior.low,prior.high,ts)
                    break
    return [z for z in zones if z["active"]]


def pools(results, coverage_start, tick):
    """Confirmed swing/equal-level proxies; coverage required for untouched claims."""
    result = []
    for scope,data in results.items():
        previous = {}
        for s in data["swings"]:
            side,price,ts = s["side"],s["price"],s["confirmed_ts"]
            if ts >= coverage_start:
                result.append(dict(scope=scope,side=side,price=price,confirmed_ts=ts,kind="swing"))
                p = previous.get(side)
                if p and p["confirmed_ts"] >= coverage_start and abs(p["price"]-price) <= 3*tick:
                    result.append(dict(scope=scope,side=side,price=max(price,p["price"]) if side=="high" else min(price,p["price"]),confirmed_ts=ts,kind="equal_levels"))
            previous[side] = s
    return result


def crossed(bar,pool):
    return bar.high >= pool["price"] if pool["side"] == "high" else bar.low <= pool["price"]


def raids(bars, levels):
    """First post-confirmation touch must wick beyond level and close back."""
    result = []
    for p in levels:
        for b in bars:
            if b.ts < p["confirmed_ts"]:
                continue
            if crossed(b,p):
                if (p["side"] == "high" and b.high > p["price"] >= b.close) or (p["side"] == "low" and b.low < p["price"] <= b.close):
                    result.append(dict(p,ts=b.ts+60,extreme=b.high if p["side"]=="high" else b.low))
                break
    return result


def consolidation(bars, raid_ts):
    prior = [b for b in bars if b.ts+60 < raid_ts][-12:]
    if len(prior) < 12:
        return False
    ranges = median(b.high-b.low for b in prior)
    return ranges > 0 and max(b.high for b in prior)-min(b.low for b in prior) <= 4*ranges


def candidate_for(direction, zone, levels, bars, raid, bid, ask, tick, cost, now, model):
    bull = direction == "bullish"
    entry = ask if bull else bid
    # Tick-rounded stop, strictly outside structural invalidation.
    extreme = (min(zone["low"],raid["extreme"]) if bull else max(zone["high"],raid["extreme"])) if raid else (zone["low"] if bull else zone["high"])
    stop = (math.floor(extreme/tick+1e-8)-1)*tick if bull else (math.ceil(extreme/tick-1e-8)+1)*tick
    possible = [p for p in levels if p["side"] == ("high" if bull else "low") and
                (p["price"] > entry if bull else p["price"] < entry) and
                not any(crossed(b,p) for b in bars if b.ts >= p["confirmed_ts"])]
    if not possible:
        return None,"no_untouched_target"
    target_pool = min(possible,key=lambda p:abs(p["price"]-entry))
    target = target_pool["price"]
    risk = entry-stop if bull else stop-entry
    reward = abs(target-entry)
    if stop<=0 or risk<=0 or (reward-cost)/(risk+cost) < MIN_RR:
        return None,"insufficient_structural_reward_risk"
    return dict(model=model,side="BUY" if bull else "SELL",trigger_ts=zone["retest_ts"],
                observed_ts=now,entry_reference=entry,stop_reference=stop,target_reference=target,
                estimated_net_rr=(reward-cost)/(risk+cost),cost_points=cost,zone=zone,
                raid=raid,target_pool=target_pool,executable=False,execution_enabled=False,live_probability=None,
                version=VERSION),None


def scan(one, five, now, *, bid, ask, quote_ts, tick, cost_points=0, max_spread=1, depth_imbalance=None):
    if not all(math.isfinite(x) for x in (now,tick,cost_points,max_spread)) or tick<=0 or cost_points<0 or max_spread<=0:
        raise ValueError("invalid discovery settings")
    one = closed_suffix(one,60,now)
    five = closed_suffix(five,300,now)
    trigger = one[-1].ts+60 if one else None
    hour = datetime.fromtimestamp(now,timezone.utc).hour
    report = dict(version=VERSION,trigger_ts=trigger,observed_ts=now,
                  session_utc="00-08" if hour<8 else "08-13" if hour<13 else "13-21" if hour<21 else "21-24",
                  biases={},zone_counts={},reasons=[],candidates=[],execution_enabled=False,live_probability=None)
    if len(one)<22 or now-trigger>=60:
        report["reasons"].append("warming_up_or_stale_candles")
        return report
    if quote_ts is None or bid is None or ask is None or not all(math.isfinite(x) for x in (quote_ts,bid,ask)) or not 0<=now-quote_ts<=5 or not 0<bid<=ask or ask-bid>max_spread:
        report["reasons"].append("stale_or_wide_quote")
        return report
    frames = {"1m":(one,60),"5m":(five,300),"15m":(aggregate(five,300,900,now),900),"1h":(aggregate(five,300,3600,now),3600)}
    results = {k:structure(bs,now,interval) for k,(bs,interval) in frames.items()}
    report["biases"] = {k:v["bias"] for k,v in results.items()}
    report["market_context"] = capture_context(one,now,report["biases"],bid=bid,ask=ask,quote_ts=quote_ts,tick=tick,depth_imbalance=depth_imbalance)
    if not results["1m"]["ready"]:
        report["reasons"].append("structure_not_ready")
        return report
    levels = pools(results,one[0].ts,tick)
    report["pool_count"] = len(levels)
    recent_raids = [r for r in raids(one,levels) if trigger-1800 <= r["ts"] < trigger]
    zones = zone_history(one,results["1m"]["events"])
    report["zone_counts"] = {kind:sum(z["kind"]==kind for z in zones) for kind in ("FVG","IFVG","BPR","OB","breaker")}
    report["recent_raids"] = sorted(recent_raids,key=lambda r:r["ts"])[-12:]
    for direction in ("bullish","bearish"):
        retests = [z for z in zones if z["retest_ts"]==trigger and z["direction"]==direction and trigger-z["formed_ts"]<=1800]
        if not retests:
            report["reasons"].append(direction+":no_fresh_zone_retest")
            continue
        if results["1m"]["bias"] != direction:
            report["reasons"].append(direction+":current_structure_bias_conflict")
            continue
        events = [e for e in results["1m"]["events"] if e.get("direction")==direction and e.get("displacement") is True and trigger-1800 <= e["ts"] < trigger]
        if not events:
            report["reasons"].append(direction+":no_recent_displaced_break")
            continue
        found = False
        for z in sorted(retests,key=lambda z:(z["formed_ts"],z["kind"]),reverse=True):
            # Displaced market shift must follow raid and precede/equal zone formation.
            prior = [e for e in events if e["ts"]<=z["formed_ts"]]
            raid = next((r for r in sorted(recent_raids,key=lambda r:r["ts"],reverse=True)
                         if r["side"]==("low" if direction=="bullish" else "high") and
                         (r["scope"]!="1m" or r["kind"]=="equal_levels") and
                         any(e["kind"]=="MSS_candidate" and r["ts"]<e["ts"] for e in prior)),None)
            if raid:
                matched = next(e for e in reversed(prior) if e["kind"]=="MSS_candidate" and raid["ts"]<e["ts"])
                model = "consolidation_raid_reversal" if consolidation(one,raid["ts"]) else "liquidity_raid_reversal"
            elif any(e["kind"]=="BOS" for e in prior) and results["5m"]["bias"]==direction:
                matched = next(e for e in reversed(prior) if e["kind"]=="BOS")
                model = "structure_continuation"
            elif z["kind"] in ("IFVG","BPR","breaker") and prior and results["1m"]["bias"]==direction:
                matched = prior[-1]
                model = "zone_flip_retest"
            else:
                report["reasons"].append(direction+":missing_raid_shift_or_aligned_break")
                continue
            c,reason = candidate_for(direction,z,levels,one,raid,bid,ask,tick,cost_points,now,model)
            if c:
                c["structure_event"] = matched
                c["biases"] = report["biases"]
                c["session_utc"] = report["session_utc"]
                c["market_context"] = report["market_context"]
                report["candidates"].append(c)
                found = True
                break
            report["reasons"].append(direction+":"+reason)
        if not found:
            report["reasons"].append(direction+":no_qualified_structure_setup")
    report["reasons"] = list(dict.fromkeys(report["reasons"]))
    return report
