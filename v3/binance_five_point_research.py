"""Simple gold-session benchmark and five-point opportunity research. Offline only."""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path

from binance_archive import SYMBOLS, checksum, location
from binance_replay import Tape, load_tape, load_candles, reconcile, start_ms, stress, bad_between, revision
from gold_session_calendar import GoldCalendar, utc_days
from historical_backtest import write_exclusive
from historical_import import Candle
from historical_reporting import summarize
from historical_timeframes import combine
from historical_strategy import scan as legacy_scan, MODELS
from structure import structure
from structure_discovery import zone_history

VERSION="binance-five-point-v1"
POLICIES=("clock_long","clock_short","bias_15m","legacy_delta","legacy_delta_structural",
          "two_setup_fixed","two_setup_structural","two_setup_delta")
RULES={
    "clock_long":"BUY every probe, fixed stop and target",
    "clock_short":"SELL every probe, fixed stop and target",
    "bias_15m":"Follow known 15m bias, fixed stop and target",
    "legacy_delta":"Existing OHLC strategy candidate plus signed delta, fixed stop and target; first candidate per minute",
    "legacy_delta_structural":"Same legacy candidate with its structural stop and fixed target",
    "two_setup_fixed":"Two explicit setups, fixed stop and target",
    "two_setup_structural":"Same two setups with one-tick structural stop",
    "two_setup_delta":"Two setups, structural stop plus signed delta",
}


class SessionFrames:
    """Only actual, reconciled in-session bars. Retain closed HTF across scheduled gaps.
    For HTF structure, ordinal time represents observed trading bars, not wall time.
    Map event/pivot timestamps back to actual closes/opens before using them.
    """
    def __init__(self):
        self.series={i:deque(maxlen=180 if i==60 else 100) for i in (60,300,900,3600)}
        self.pending={i:[] for i in (300,900,3600)}
        self.cache={};self.previous=None
    def start_session(self):
        self.series[60].clear()
        self.series[300].clear()
        for q in self.pending.values():q.clear()
        self.cache.clear();self.previous=None
    def invalidate(self):
        for q in self.series.values():q.clear()
        self.start_session()
    def advance(self,b):
        if self.previous is not None and b.ts!=self.previous+60:
            self.invalidate()
        self.previous=b.ts
        self.series[60].append(b)
        for i,q in self.pending.items():
            start=b.ts//i*i
            if q and q[0].ts//i*i!=start:q.clear()
            q.append(b)
            if b.ts+60==start+i:
                if len(q)==i//60 and q[0].ts==start:
                    self.series[i].append(combine(q,start));self.cache.pop(i,None)
                q.clear()
    def result(self,i,now):
        bars=list(self.series[i])
        # HTF can use last trading-session bar during current session warmup;
        # do not claim readiness if no bar or a future bar exists.
        if not bars or bars[-1].ts+i>now:
            return dict(ready=False,bias="unknown",swings=[],events=[])
        if i==60:
            return structure(bars,now,interval=i)
        if i in self.cache:return self.cache[i]
        ordinal=[Candle(k*i,b.open,b.high,b.low,b.close,b.volume) for k,b in enumerate(bars)]
        res=structure(ordinal,len(bars)*i,interval=i)
        for e in res["events"]:e["ts"]=bars[e["ts"]//i-1].ts+i
        for s in res["swings"]:
            s["pivot_ts"]=bars[s["pivot_ts"]//i].ts
            s["confirmed_ts"]=bars[s["confirmed_ts"]//i-1].ts+i
        self.cache[i]=res
        return res


def simple_candidate(frames,now,previous,tick):
    """Two causal hypotheses; previous session range only after fully verified close."""
    one=list(frames.series[60]);five=frames.result(300,now)
    biases={k:frames.result(i,now)["bias"] for k,i in (("1m",60),("5m",300),("15m",900),("1h",3600))}
    if len(one)<22 or biases["1m"] not in ("bullish","bearish"):
        return None,"warming_or_unknown_1m"
    direction=biases["1m"];bull=direction=="bullish"
    if biases["5m"]!=direction:return None,"5m_not_aligned"
    events=[e for e in five["events"] if e.get("direction")==direction and e.get("displacement") is True
            and now-1800<=e["ts"]<=now]
    if not events:return None,"no_5m_displacement"
    s=frames.result(60,now);zones=[z for z in zone_history(one,s["events"]) if z["kind"]=="FVG"
            and z["direction"]==direction and z["retest_ts"]==now and now-z["formed_ts"]<=1800]
    if not zones:return None,"no_fresh_fvg_rejection"
    z=max(zones,key=lambda a:a["formed_ts"])
    prior=[e for e in events if e["ts"]<=z["formed_ts"]]
    if not prior:return None,"displacement_after_zone"
    extreme=z["low"] if bull else z["high"];raid=None;model=None
    # Reversal needs the prior completed session's level and a confirmed 5m shift.
    if previous is not None:
        # First touch within current retained one-minute suffix only. If earlier
        # history was truncated, do not claim a first touch (caller supplies session raid).
        raid=previous.get("raid_low" if bull else "raid_high")
        if raid and now-1800<=raid["ts"]<now and any(e["kind"]=="MSS_candidate" and raid["ts"]<e["ts"] for e in prior):
            extreme=(min if bull else max)(extreme,raid["extreme"]);model="liquidity_reversal"
    if model is None:
        if biases["1h"]==biases["15m"]==direction and any(e["kind"]=="BOS" for e in prior):
            model="trend_continuation"
        else:return None,"no_aligned_continuation_or_raid"
    stop=(math.floor(extreme/tick+1e-8)-1)*tick if bull else (math.ceil(extreme/tick-1e-8)+1)*tick
    return dict(model=model,side="BUY" if bull else "SELL",trigger_ts=now,
                structural_stop=stop,zone=z["kind"],biases=biases,setup=dict(zone=z,raid=raid if model=="liquidity_reversal" else None),
                executable=False),None


def observe_prior_range(previous,b):
    if previous is None:return
    for side,level in (("low",previous["low"]),("high",previous["high"])):
        touched="touched_"+side
        if previous.get(touched):continue
        crossing=b.low<=level if side=="low" else b.high>=level
        if crossing:
            previous[touched]=True
            reclaimed=b.low<level<=b.close if side=="low" else b.high>level>=b.close
            if reclaimed:previous["raid_"+side]=dict(ts=b.ts+60,price=level,extreme=b.low if side=="low" else b.high)


class TickPaths:
    """Minute extrema accelerate first-passage queries; crossing order comes from prints."""
    def __init__(self,tape,bad,cfg,start,end):
        self.tape=tape;self.bad=bad;self.cfg=cfg;self.start=start;self.end=end
        self.ranges={};self.gaps=[]
        t=tape.times;p=tape.prices
        for i in range(1,len(t)):
            if t[i]-t[i-1]>cfg["max_trade_age_ms"]:self.gaps.append(t[i])
        for stamp in range(start//60000*60000,end,60000):
            lo,hi=bisect_left(t,stamp),bisect_left(t,stamp+60000)
            if lo<hi:self.ranges[stamp]=(lo,hi,min(p[lo:hi]),max(p[lo:hi]))
    def entry(self,trigger):
        begin=trigger+self.cfg["latency_ms"];h=trigger+self.cfg["horizon_minutes"]*60000
        if trigger<self.start or h>self.end:return None,"session_boundary"
        j=bisect_left(self.tape.times,begin)
        if j>=len(self.tape.times) or self.tape.times[j]>begin+self.cfg["max_entry_wait_ms"] or self.tape.times[j]>=h:
            return None,"no_timely_entry_print"
        return j,None
    def run(self,trigger,side,model,stop=None):
        cfg=self.cfg;tape=self.tape;t=tape.times;p=tape.prices;h=trigger+cfg["horizon_minutes"]*60000
        j,why=self.entry(trigger)
        if why:return dict(status="skipped",reason=why)
        sign=1 if side=="BUY" else -1;entry=p[j];entry_ms=t[j]
        stop=entry-sign*cfg["stop_points"] if stop is None else stop
        risk=sign*(entry-stop);target=entry+sign*cfg["target_points"]
        if risk<=0 or stop<=0 or target<=0:return dict(status="skipped",reason="invalid_entry_risk")
        mfe=mae=0.;last=entry_ms;last_price=entry
        def result(status,reason,ts,price=None):
            net=sign*(price-entry)-cfg["cost_points"] if price is not None else None
            return dict(status=status,reason=reason,trigger_ts=trigger//1000,entry_ms=entry_ms,exit_ms=ts,entry=entry,
                        initial_stop=stop,target=target,risk_points=risk,exit_price=price,net_points=net,
                        net_r=net/(risk+cfg["cost_points"]) if net is not None else None,mfe_points=mfe,mae_points=mae,
                        ambiguous_candles=0,side=side,model=model)
        if bad_between(self.bad,trigger,entry_ms+1):return result("censored","unreconciled_entry_minute",h)
        end_i=bisect_left(t,h)
        while j<end_i:
            m=t[j]//60000*60000;lo,hi,low,high=self.ranges[m];hi=min(hi,end_i)
            # Jump only a complete noncrossing, reconciled minute with no stale transition.
            complete=(j==lo and hi==self.ranges[m][1])
            safe=(low>stop and high<target) if sign==1 else (high<stop and low>target)
            gap_index=bisect_right(self.gaps,last)
            no_gap=gap_index==len(self.gaps) or self.gaps[gap_index]>t[hi-1]
            if complete and safe and no_gap and t[j]-last<=cfg["max_trade_age_ms"] and not bad_between(self.bad,last,t[hi-1]+1):
                mfe=max(mfe,sign*((high if sign==1 else low)-entry))
                mae=max(mae,-sign*((low if sign==1 else high)-entry))
                last=t[hi-1];last_price=p[hi-1];j=hi;continue
            for k in range(j,hi):
                ts,price=t[k],p[k]
                if ts-last>cfg["max_trade_age_ms"] or bad_between(self.bad,last,ts+1):
                    return result("censored","unreconciled_or_stale_path",h)
                move=sign*(price-entry)
                if sign*(price-stop)<=0:return result("complete","stop",ts,price)
                if sign*(price-target)>=0:return result("complete","target",ts,target)
                mfe=max(mfe,move);mae=max(mae,-move);last=ts;last_price=price
            j=hi
        if h-last>cfg["max_trade_age_ms"] or bad_between(self.bad,last,h):
            return result("censored","unreconciled_or_stale_timeout",h)
        return result("complete","timeout",h,last_price)


def delta_gate(tape,bad,trigger,start,cfg,side):
    begin=trigger-cfg["window_seconds"]*1000
    if begin<start or bad_between(bad,begin,trigger):return None,"flow_unavailable"
    a,b=bisect_left(tape.times,begin),bisect_left(tape.times,trigger)
    if a==b or trigger-tape.times[b-1]>cfg["max_trade_age_ms"]:return None,"flow_unavailable"
    total=math.fsum(tape.sizes[a:b]);signed=math.fsum(tape.sizes[i]*(1 if tape.buys[i] else -1) for i in range(a,b))
    if total<=0:return None,"flow_unavailable"
    frac=signed/total
    return frac,None if frac*(1 if side=="BUY" else -1)>=cfg["delta_threshold"] else "delta_disagreement"


def schedule(rows,policy):
    blocked=-1;trades=[];skips=Counter();decisions=[]
    for row in rows:
        out=row["outcomes"].get(policy)
        if out is None:
            why=row["reasons"].get(policy,"no_signal")
        elif row["trigger_ms"]<=blocked:why="overlap"
        elif out["status"]=="skipped":why=out["reason"]
        else:
            why="admitted";trades.append(out);blocked=out["exit_ms"]
        skips[why]+=1;decisions.append(why)
    return trades,dict(skips),decisions


def metrics(trades,cfg):
    m=summarize(trades);s=summarize([stress(r,cfg) for r in trades])
    return dict(base=m,stress=s,target_hit_rate=(m["outcomes"].get("target",0)/m["complete"] if m["complete"] else None))


def opportunities(rows,policy):
    """Fixed-stop independent direction probes; not mutually executable P&L."""
    population=Counter();captured=Counter();reasons=Counter()
    for row in rows:
        for direction,probe in (("BUY","clock_long"),("SELL","clock_short")):
            b=row["outcomes"].get(probe)
            if b is None or b["status"]!="complete":
                population["unscored"]+=1;continue
            if b["reason"]!="target":
                population["not_target"]+=1;continue
            population["target"]+=1
            alt=row["outcomes"].get(policy)
            if alt is not None and alt.get("side")==direction:
                captured["signal"]+=1
                if alt.get("status")=="complete" and alt["reason"]=="target":
                    captured["target"]+=1
                    if row.get("admissions",{}).get(policy)=="admitted":captured["scheduled_target"]+=1
                    else:reasons["matching_target_not_admitted"]+=1
                else:reasons["signal_other_outcome"]+=1
            else:reasons["opposite_signal" if alt else row["reasons"].get(policy,"no_signal")]+=1
    return dict(population=dict(population),matching_signals=captured["signal"],matching_targets=captured["target"],scheduled_matching_targets=captured["scheduled_target"],
                missed_reasons=dict(reasons),note="Independent overlapping fixed-stop/target probes; not distinct market swings or portfolio P&L.")


def session_research(tape,bars,bad,frames,previous,start,end,cfg,partial=False):
    frames.start_session()
    p=TickPaths(tape,bad,cfg,start,end);rows=[];readiness=Counter();coverage=Counter()
    previous=dict(previous) if previous else None
    if partial:
        # First-touch claims are unavailable if the opening is absent.
        previous=None
    for b in bars:
        now=b.ts+60;trigger=now*1000
        if b.ts*1000 in bad:
            frames.invalidate();previous=None;coverage["unreconciled_minute"]+=1;continue
        frames.advance(b);observe_prior_range(previous,b)
        if trigger+cfg["horizon_minutes"]*60000>end:coverage["near_close"]+=1;continue
        if now//60%cfg["probe_minutes"]:continue
        biases={k:frames.result(i,now)["bias"] for k,i in (("1m",60),("5m",300),("15m",900),("1h",3600))}
        for key,bias in biases.items():readiness[key+"_"+("unknown" if bias=="unknown" else "known")]+=1
        outcomes={};reasons={};candidates={}
        for key,side in (("clock_long","BUY"),("clock_short","SELL")):
            outcomes[key]=p.run(trigger,side,key)
        if biases["15m"] in ("bullish","bearish"):
            side="BUY" if biases["15m"]=="bullish" else "SELL"
            outcomes["bias_15m"]=dict(outcomes["clock_long" if side=="BUY" else "clock_short"],model="bias_15m")
        else:reasons["bias_15m"]="unknown_15m"
        original,why=legacy_scan(frames,cfg["tick"])
        if original:
            c=min(original,key=lambda v:(MODELS.index(v["model"]),v["side"]));frac,why=delta_gate(tape,bad,trigger,start,cfg,c["side"])
            if why is None:
                candidates["legacy_delta"]=dict(c,delta_fraction=frac)
                outcomes["legacy_delta"]=dict(outcomes["clock_long" if c["side"]=="BUY" else "clock_short"],model=c["model"])
                outcomes["legacy_delta_structural"]=p.run(trigger,c["side"],c["model"],c["structural_stop"])
            else:
                reasons["legacy_delta"]=reasons["legacy_delta_structural"]=why
        else:
            reasons["legacy_delta"]=reasons["legacy_delta_structural"]=why
        c,why=simple_candidate(frames,now,previous,cfg["tick"])
        if c is not None:
            candidates["two_setup"]=c
            outcomes["two_setup_fixed"]=dict(outcomes["clock_long" if c["side"]=="BUY" else "clock_short"],model=c["model"])
            outcomes["two_setup_structural"]=p.run(trigger,c["side"],c["model"],c["structural_stop"])
            frac,why=delta_gate(tape,bad,trigger,start,cfg,c["side"])
            if why is None:outcomes["two_setup_delta"]=outcomes["two_setup_structural"]
            else:reasons["two_setup_delta"]=why
            candidates["two_setup"]["delta_fraction"]=frac
        else:
            for key in ("two_setup_fixed","two_setup_structural","two_setup_delta"):reasons[key]=why
        rows.append(dict(trigger_ms=trigger,biases=biases,previous_session=previous.get("day") if previous else None,
                         candidates=candidates,outcomes=outcomes,reasons=reasons))
    return rows,dict(readiness),dict(coverage)


class Archives:
    def __init__(self,root,symbol,kind):
        self.root=root;self.symbol=symbol;self.kind=kind;self.cache={};self.audits={}
    def paths(self,day):
        return {k:location(self.root,self.symbol,day,k)[0] for k in (self.kind,"klines")}
    def available(self,day):
        return all(p.is_file() and p.with_name(p.name+".CHECKSUM").is_file() for p in self.paths(day).values())
    def load(self,day):
        if day in self.cache:return self.cache[day]
        paths=self.paths(day);hashes={k:checksum(p) for k,p in paths.items()}
        start=start_ms(day);tape=load_tape(paths[self.kind],self.kind,start)
        bars,expected=load_candles(paths["klines"],start);bad,audit=reconcile(tape,expected)
        audit=dict(audit,source_hashes=hashes,tape_kind=self.kind)
        self.audits[day]=audit
        self.cache[day]=(tape,bars,bad)
        if len(self.cache)>2:del self.cache[next(iter(self.cache))]
        return self.cache[day]
    def session(self,start,end):
        joined=Tape();joined.kind=self.kind;bars=[];bad={}
        for day in utc_days(start,end):
            tape,bs,issues=self.load(day)
            a,b=bisect_left(tape.times,start),bisect_left(tape.times,end)
            for key in ("times","prices","sizes","buys"):
                getattr(joined,key).extend(getattr(tape,key)[a:b])
            bars.extend(b for b in bs if start<=b.ts*1000<end)
            bad.update({k:v for k,v in issues.items() if start<=k<end})
        if len(bars)!=(end-start)//60000 or any(b.ts*1000!=start+i*60000 for i,b in enumerate(bars)):
            raise ValueError("incomplete session candle coverage")
        return joined,bars,bad


def run(root,symbol,kind,start,end,calendar,cfg,partial_first=False,notify=print,warmup_start=None):
    if warmup_start and warmup_start>start:raise ValueError("warmup start must precede evaluation start")
    sessions=list(calendar.sessions(warmup_start or start,end))
    if len(sessions)>40:raise ValueError("at most 40 sessions including warmup per report")
    if not sessions:raise ValueError("no sessions in date range")
    archives=Archives(root,symbol,kind)
    plans=[]
    for i,(day,op,cl) in enumerate(sessions):
        actual=op
        for j,utc in enumerate(utc_days(op,cl)):
            if not archives.available(utc):
                if partial_first and i==0 and j==0 and start_ms(utc)+86400000<cl:
                    actual=start_ms(utc)+86400000
                else:raise ValueError("missing archive/checksum for "+utc)
        plans.append((day,op,cl,actual))
    frames=SessionFrames();previous=None;results=[];warmup=[];all_trades=defaultdict(list);all_rows=[]
    for day,op,cl,actual in plans:
        notify(f"Replay session {day}: {datetime.fromtimestamp(actual/1000,timezone.utc).isoformat()} to {datetime.fromtimestamp(cl/1000,timezone.utc).isoformat()}")
        tape,bars,bad=archives.session(actual,cl)
        partial=actual!=op
        if day<start:
            frames.start_session()
            for b in bars:
                if b.ts*1000 in bad:frames.invalidate()
                else:frames.advance(b)
            previous=dict(day=day,high=max(b.high for b in bars),low=min(b.low for b in bars),close=bars[-1].close) if not partial and not bad else None
            warmup.append(dict(day=day,partial=partial,unreconciled_minutes=len(bad),bar_count=len(bars)))
            continue
        rows,readiness,coverage=session_research(tape,bars,bad,frames,previous,actual,cl,cfg,partial)
        daily={}
        for policy in POLICIES:
            trades,skips,decisions=schedule(rows,policy)
            daily[policy]=dict(metrics=metrics(trades,cfg),dispositions=skips,decisions=decisions)
            for row,decision in zip(rows,decisions):
                row.setdefault("admissions",{})[policy]=decision
            all_trades[policy].extend(trades)
        results.append(dict(day=day,scheduled_open_ms=op,observed_open_ms=actual,close_ms=cl,partial=partial,
                            previous_completed_session=previous,bar_count=len(bars),unreconciled_minutes=len(bad),
                            readiness=readiness,coverage=coverage,policies=daily,rows=rows))
        all_rows.extend(rows)
        # A previous session reference must be complete and reconciled. Never promote
        # a partial or corrupted day's high/low as a confirmed previous session.
        previous=dict(day=day,high=max(b.high for b in bars),low=min(b.low for b in bars),
                      close=bars[-1].close) if not partial and not bad else None
        notify(f"  {len(rows)} probes; prior session context {'available' if previous else 'unverified'}")
    summary={}
    for policy in POLICIES:
        groups=defaultdict(list)
        for t in all_trades[policy]:groups[t["model"]].append(t)
        summary[policy]=dict(metrics=metrics(all_trades[policy],cfg),opportunities=opportunities(all_rows,policy),
                             models={k:metrics(v,cfg) for k,v in sorted(groups.items())})
    return dict(version=VERSION,source_revision=revision(),research_code_sha256=hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n",b"\n")).hexdigest(),
                calendar_code_sha256=hashlib.sha256(Path(__file__).with_name("gold_session_calendar.py").read_bytes().replace(b"\r\n",b"\n")).hexdigest(),
                symbol=symbol,tape_kind=kind,settings=cfg,session_dates=[start,end],
                calendar=dict(reference="COMEX regular hours proxy, America/New_York",overrides=calendar.overrides,
                              coverage=[d.isoformat() for d in calendar.coverage] if calendar.coverage else None,
                              source_note=calendar.source_note,holiday_schedule_verified=False),
                rules=RULES,source_audits=archives.audits,warmup_sessions=warmup,summary=summary,sessions=results,
                execution_enabled=False,live_trading_ready=False,live_probability=None,
                limitations=["Exploratory, not validated; no execution or automatic policy selection.",
                             "All policies evaluated on the same periodic probe grid; no independent strategy opportunities between probes are counted. Set probe_minutes=1 for every closed minute.",
                             "Fixed 5-point target and configurable fixed stop on original trade prints, no guarantee of fills; cost and stress are hypothetical round-trip charges.",
                             "Structural stop policies have variable risk; points are per unit, not equal-risk sizing.",
                             "Opportunities are independent direction probes from the same timestamp with identical fixed barriers, not distinct swings or executable portfolio profits.",
                             "Only verified active-session candles enter the context; higher-timeframe structure uses ordinal closed trading bars across planned breaks. Incomplete UTC-aligned HTF buckets are dropped; 1m and 5m restart at each session, unexpected gaps reset all.",
                             "Pre-window warmup only when explicitly supplied; knownness reported. Previous session levels require full observed, reconciled session. Initial partial-session smoke tests are not qualification evidence.",
                             "No historical quotes, funding, fixed ticket costs or depth reconstruction. Archive reconciliation is not proof of trade completeness.",
                             "Holiday overrides are a research proxy, not a verified Binance or Delta trading calendar."])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ("root","symbol","start","end","out"):p.add_argument("--"+k,required=True,**({"choices":SYMBOLS} if k=="symbol" else {}))
    p.add_argument("--tape-kind",choices=("trades","aggTrades"),default="trades")
    p.add_argument("--calendar",help="Explicit holiday overrides; omit for regular hours only")
    p.add_argument("--warmup-start",help="Optional preceding session date; no scoring before --start")
    p.add_argument("--allow-partial-first-session",action="store_true",help="Explicit smoke test only; clip missing first UTC archive")
    p.add_argument("--tick",type=float,default=.01)
    p.add_argument("--target-points",type=float,default=5.)
    p.add_argument("--stop-points",type=float,default=5.)
    p.add_argument("--cost-points",type=float,default=.2)
    p.add_argument("--stress-cost-points",type=float,default=.4)
    p.add_argument("--probe-minutes",type=int,default=1)
    p.add_argument("--horizon-minutes",type=int,default=60)
    p.add_argument("--window-seconds",type=int,default=120)
    p.add_argument("--delta-threshold",type=float,default=.1)
    p.add_argument("--latency-ms",type=int,default=250)
    p.add_argument("--max-entry-wait-ms",type=int,default=5000)
    p.add_argument("--max-trade-age-ms",type=int,default=60000)
    a=p.parse_args()
    cfg={k:v for k,v in vars(a).items() if k not in ("root","symbol","start","end","out","calendar","tape_kind","allow_partial_first_session","warmup_start")}
    dest=Path(a.out)
    try:
        if any(not math.isfinite(v) or v<=0 for v in cfg.values()) or cfg["stress_cost_points"]<=cfg["cost_points"] or cfg["target_points"]<=cfg["stress_cost_points"] or cfg["delta_threshold"]>1 or cfg["probe_minutes"]>60 or cfg["horizon_minutes"]>480 or cfg["window_seconds"]>3600:
            raise ValueError("invalid research settings")
        if dest.exists() or dest.is_symlink():raise ValueError("output already exists")
        result=run(a.root,a.symbol,a.tape_kind,a.start,a.end,GoldCalendar.load(a.calendar),cfg,a.allow_partial_first_session,lambda s:print(s,flush=True),a.warmup_start)
        dest.parent.mkdir(parents=True,exist_ok=True);write_exclusive(dest,result)
        for policy,st in result["summary"].items():
            b=st["metrics"]["base"];s=st["metrics"]["stress"];hit=st["metrics"]["target_hit_rate"]
            print(f"{policy}: n={b['complete']}, TP hit={hit}, net={b['net_points']}, stress={s['net_points']}",flush=True)
    except (ValueError,OSError,KeyError,ArithmeticError) as exc:p.error(str(exc))


if __name__=="__main__":main()
