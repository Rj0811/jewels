"""Causal Binance exit counterfactuals, separate from live trading and entry research."""
import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path

from binance_archive import location
from binance_replay import POLICIES, bad_between, eligible, evidence, outcome, start_ms, stress
from historical_backtest import write_exclusive
from historical_reporting import summarize

VERSION = "binance-exit-research-v1"
EXITS = ("fixed_2r", "partial_1r_2r", "partial_1r_be_2r", "partial_1r_trail_2r",
         "partial_1r_swing_2r", "liquidity_target", "atr_floor_2r")
RULES = {
    "fixed_2r": "Original reference outcome; unchanged entry, structural stop and 2R target.",
    "partial_1r_2r": "50% at 1R; remaining 50% keeps original stop and 2R target.",
    "partial_1r_be_2r": "50% at 1R; remaining stop moves to entry price (before costs), target 2R.",
    "partial_1r_trail_2r": "50% at 1R; remaining stop ratchets one original R behind observed favorable extreme, never below entry in signed price, target 2R.",
    "partial_1r_swing_2r": "50% at 1R; remaining stop starts at entry, ratchets one tick beyond a newly confirmed post-entry 3-bar 1m swing, target 2R.",
    "liquidity_target": "Original stop and nearest recorded structural liquidity pool; skip missing or invalid pool.",
    "atr_floor_2r": "Original stop or wider stop at 1× 14-bar simple ATR, rounded outward to tick, whichever is farther; target 2× adjusted risk.",
}


def skip(reason):
    return dict(status="skipped", reason=reason)


def atr_before(bars, bad, trigger):
    """14 true ranges plus previous close, all from reconciled closed minutes."""
    i = bisect_left(bars, trigger // 1000, key=lambda b: b.ts)
    if i < 15:
        return None
    window = bars[i-15:i]
    if window[-1].ts * 1000 + 60000 != trigger or any(
        b.ts * 1000 in bad for b in window
    ) or any(b.ts-a.ts != 60 for a,b in zip(window,window[1:])):
        return None
    return math.fsum(max(b.high-b.low, abs(b.high-a.close), abs(b.low-a.close))
                     for a,b in zip(window,window[1:])) / 14


def swings_after(bars, bad, entry_ms, horizon, sign, tick):
    """A 3-bar pivot is known only after the right-hand minute closes.
    Exclude any pivot using a candle that opened before the entry.
    """
    first = bisect_left(bars, math.ceil(entry_ms/1000), key=lambda b: b.ts)
    events = []
    for i in range(first+1,len(bars)-1):
        a,b,c = bars[i-1:i+2]
        confirmation = (c.ts+60)*1000
        if confirmation >= horizon:
            break
        if b.ts-a.ts != 60 or c.ts-b.ts != 60 or any(x.ts*1000 in bad for x in (a,b,c)):
            continue
        if sign == 1 and b.low < min(a.low,c.low):
            events.append((confirmation,(math.floor(b.low/tick+1e-8)-1)*tick))
        elif sign == -1 and b.high > max(a.high,c.high):
            events.append((confirmation,(math.ceil(b.high/tick-1e-8)+1)*tick))
    return events


def alternative(tape, bars, bad, c, ref, cfg, mode):
    """Simulate on the exact verified original entry; no future price inputs.
    Each leg is a fraction of the original position, cost prorated by fraction.
    A crossed limit is modeled at the limit; a crossed stop uses the print.
    """
    if mode == "fixed_2r":
        return ref
    if mode not in EXITS:
        raise ValueError("unknown exit policy")
    if ref["status"] == "skipped":
        return skip(ref["reason"])
    trigger = c["trigger_ts"]*1000
    horizon = trigger+cfg["horizon_minutes"]*60000
    entry_ms,entry = ref["entry_ms"],ref["entry"]
    stop = ref["initial_stop"]
    sign = 1 if c["side"] == "BUY" else -1
    risk = ref["risk_points"]
    cost = cfg["cost_points"]
    if mode == "atr_floor_2r":
        atr = atr_before(bars,bad,trigger)
        if atr is None or atr <= 0:
            return skip("atr_unavailable")
        if atr > risk:
            raw = entry-sign*atr; tick = cfg["tick"]
            stop = (math.floor(raw/tick+1e-8) if sign==1 else math.ceil(raw/tick-1e-8))*tick
            if stop <= 0:
                return skip("invalid_adjusted_stop")
            risk = sign*(entry-stop)
    target = entry+2*sign*risk
    if mode == "liquidity_target":
        target = c["structural_target"]
        if target is None:
            return skip("liquidity_target_missing")
        if target <= 0 or sign*(target-entry) <= cost:
            return skip("liquidity_target_invalid_at_entry")
    if target <= 0 or sign*(target-entry) <= cost:
        return skip("invalid_adjusted_target")
    initial_stop = stop
    partial = mode.startswith("partial_")
    legs = []; updates = []; remaining = 1.; first_target = entry+sign*risk
    mfe=mae=0.; last=entry_ms; last_price=entry
    pivots = swings_after(bars,bad,entry_ms,horizon,sign,cfg["tick"]) if mode=="partial_1r_swing_2r" else []
    cursor=0
    def result(status,reason,ts):
        gross = math.fsum(leg["fraction"]*sign*(leg["price"]-entry) for leg in legs) if status=="complete" else None
        net = gross-cost if gross is not None else None
        return dict(status=status,reason=reason,trigger_ts=c["trigger_ts"],entry_ms=entry_ms,exit_ms=ts,
                    entry=entry,initial_stop=initial_stop,final_stop=stop,target=target,risk_points=risk,
                    exit_price=math.fsum(x["fraction"]*x["price"] for x in legs) if status=="complete" else None,
                    net_points=net,net_r=net/(risk+cost) if net is not None else None,
                    mfe_points=mfe,mae_points=mae,ambiguous_candles=0,model=c["model"],side=c["side"],
                    legs=legs,stop_updates=updates,remaining_fraction=remaining,
                    realized_partial_gross_points=math.fsum(x["fraction"]*sign*(x["price"]-entry) for x in legs))
    if bad_between(bad,trigger,entry_ms+1):
        return result("censored","unreconciled_entry_minute",horizon)
    j=bisect_left(tape.times,entry_ms)
    # Same first print as original (latency cutoff ensures no earlier same-ms print).
    for k in range(j,bisect_left(tape.times,horizon)):
        t,price=tape.times[k],tape.prices[k]
        if t-last>cfg["max_trade_age_ms"] or bad_between(bad,last,t+1):
            return result("censored","unreconciled_or_stale_path",horizon)
        # Swing strict prior close; changes act before this print only if already known.
        while cursor<len(pivots) and pivots[cursor][0]<t:
            stamp,level=pivots[cursor];cursor+=1
            if remaining==.5 and stamp>legs[0]["ts"] and sign*(level-stop)>0:
                stop=level;updates.append(dict(ts=stamp,stop=stop,reason="confirmed_swing"))
        if sign*(price-stop)<=0:
            legs.append(dict(ts=t,price=price,fraction=remaining,reason="stop"));remaining=0.
            return result("complete","partial_then_stop" if len(legs)>1 else "stop",t)
        if partial and remaining==1. and sign*(price-first_target)>=0:
            legs.append(dict(ts=t,price=first_target,fraction=.5,reason="partial_1r"));remaining=.5
            if mode!="partial_1r_2r":
                stop=entry;updates.append(dict(ts=t,stop=stop,reason="partial_breakeven"))
        if sign*(price-target)>=0:
            legs.append(dict(ts=t,price=target,fraction=remaining,reason="target"));remaining=0.
            return result("complete","partial_then_target" if len(legs)>1 else "target",t)
        mfe=max(mfe,sign*(price-entry));mae=max(mae,-sign*(price-entry))
        if mode=="partial_1r_trail_2r" and remaining==.5:
            level=entry+sign*(mfe-risk)
            if sign*(level-stop)>0:
                stop=level;updates.append(dict(ts=t,stop=stop,reason="one_r_trail"))
        last=t;last_price=price
    if horizon-last>cfg["max_trade_age_ms"] or bad_between(bad,last,horizon):
        return result("censored","unreconciled_or_stale_timeout",horizon)
    legs.append(dict(ts=horizon,price=last_price,fraction=remaining,reason="timeout"));remaining=0.
    return result("complete","partial_then_timeout" if len(legs)>1 else "timeout",horizon)


def post_stop(tape,bad,c,ref,cfg,include_frames=False):
    """Observed path after original stop, not a simulated re-entry or profit."""
    if ref["status"]!="complete" or ref["reason"]!="stop":
        return None
    t0=ref["exit_ms"];horizon=c["trigger_ts"]*1000+cfg["horizon_minutes"]*60000
    sign=1 if c["side"]=="BUY" else -1
    j=bisect_left(tape.times,t0)
    # Resolve the original crossing within the timestamp, not merely by timestamp.
    while j<len(tape.times) and tape.times[j]==t0 and sign*(tape.prices[j]-ref["initial_stop"])>0:
        j+=1
    if j==len(tape.times) or tape.times[j]!=t0 or tape.prices[j]!=ref["exit_price"]:
        raise ValueError("original stop print could not be identified")
    last=t0; count=0; favorable=None; adverse=None; target_ts=None; recovered_ts=None
    frames=[]; frame_key=None
    resolution=max(1000,math.ceil((horizon-c['trigger_ts']*1000)/3600000)*1000)
    def result(status,reason):
        data=dict(status=status,reason=reason,stop_ts=t0,horizon_ms=horizon,
                    last_observed_ms=last,post_stop_prints=count,
                    original_target_reached=target_ts is not None if status=="complete" or target_ts is not None else None,
                    target_ts=target_ts,entry_recovered=recovered_ts is not None if status=="complete" or recovered_ts is not None else None,
                    recovery_ts=recovered_ts,max_signed_points_from_entry=favorable,min_signed_points_from_entry=adverse)
        if include_frames:
            data.update(frames=frames,resolution_ms=resolution)
        return data
    for k in range(j+1,bisect_left(tape.times,horizon)):
        t,p=tape.times[k],tape.prices[k]
        if t-last>cfg["max_trade_age_ms"] or bad_between(bad,last,t+1):
            return result("censored","unreconciled_or_stale_path")
        move=sign*(p-ref["entry"])
        favorable=move if favorable is None else max(favorable,move)
        adverse=move if adverse is None else min(adverse,move)
        if recovered_ts is None and move>=0:
            recovered_ts=t
        if target_ts is None and sign*(p-ref["target"])>=0:
            target_ts=t
        if include_frames:
            key=((t-c["trigger_ts"]*1000)//resolution,t//60000)
            if key!=frame_key:
                frames.append(dict(first_ms=t,ts=t,open=p,high=p,low=p,close=p,count=1))
                frame_key=key
            else:
                f=frames[-1];f.update(ts=t,high=max(f["high"],p),low=min(f["low"],p),close=p,count=f["count"]+1)
        last=t;count+=1
    if horizon-last>cfg["max_trade_age_ms"] or bad_between(bad,last,horizon):
        return result("censored","unreconciled_or_stale_timeout")
    return result("complete","horizon")


def metrics(trades,cfg):
    base=summarize(trades)
    return dict(base=base,stress=summarize([stress(t,cfg) for t in trades]),
                gross_points=(base["net_points"]+base["complete"]*cfg["cost_points"] if base["complete"] else None),
                break_even_cost_points=(base["mean_net_points"]+cfg["cost_points"] if base["complete"] else None))


def pair_report(rows,entry_policy,mode,cfg):
    """Freeze original admitted cohort; compare only common completed candidates."""
    cohort=[row for row in rows if row["entry_decisions"][entry_policy]=="admitted"]
    pairs=[(row["outcomes"]["fixed_2r"],row["outcomes"][mode]) for row in cohort]
    common=[(a,b) for a,b in pairs if a["status"]==b["status"]=="complete"]
    base,alt=([a for a,b in common],[b for a,b in common])
    return dict(original_admitted=len(cohort),common_complete=len(common),
                excluded_by_status=dict(Counter(a["status"]+"/"+b["status"] for a,b in pairs if a["status"]!="complete" or b["status"]!="complete")),
                baseline=metrics(base,cfg),alternative=metrics(alt,cfg),
                net_difference=math.fsum(b["net_points"]-a["net_points"] for a,b in common),
                improved=sum(b["net_points"]>a["net_points"]+1e-9 for a,b in common),
                worsened=sum(b["net_points"]<a["net_points"]-1e-9 for a,b in common),
                note="Fixed original admissions; alternative paths may overlap. Not portfolio P&L.")


def reschedule(rows,entry_policy,mode,cfg):
    """Recompute overlap independently for each exit policy; reset at UTC date."""
    blocked=-1;decisions=[];trades=[];admitted=[]
    for row in rows:
        why=row["entry_gates"][entry_policy]
        r=row["outcomes"].get(mode)
        if why is None and row["trigger_ms"]<=blocked:
            why="overlap"
        if why is None and r is None:
            raise ValueError("eligible candidate missing exit outcome")
        if why is None and r["status"]=="skipped":
            why=r["reason"]
        if why is None:
            trades.append(r);admitted.append(row);blocked=r["exit_ms"];why="admitted"
        decisions.append(dict(index=row["index"],disposition=why))
    return dict(decisions=decisions,metrics=metrics(trades,cfg),skips=dict(Counter(d["disposition"] for d in decisions if d["disposition"]!="admitted"))),admitted,trades


def groups(admitted,trades,cfg):
    fields=("model","zone","regime","side","utc_4h","risk_band")
    out={}
    for field in fields:
        buckets=defaultdict(list)
        for row,r in zip(admitted,trades):
            if field=="risk_band":
                v=r["risk_points"]
                key=next((k for cap,k in ((.5,"<0.5"),(1,"0.5–1"),(2,"1–2"),(4,"2–4")) if v<cap-1e-8),"4+")
            else:
                key=row[field]
            buckets[key].append(r)
        out[field]={k:metrics(v,cfg) for k,v in sorted(buckets.items())}
    return out


def file_sha256(path):
    h=hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""):
            h.update(chunk)
    return h.hexdigest()


def run(root,report,entry_policies,notify=print):
    from binance_dashboard import Inspector,MAX_REPORT
    if Path(report).stat().st_size>MAX_REPORT:
        raise ValueError("report exceeds 128 MiB")
    report_hash=file_sha256(report)
    inspector=Inspector(root,[report])
    source=inspector.reports[0][1];cfg=source["settings"]
    if not entry_policies or any(p not in POLICIES for p in entry_policies):
        raise ValueError("invalid entry policies")
    entry_policies=tuple(dict.fromkeys(entry_policies))
    dates=[d["day"] for d in source["days"]]
    if dates!=sorted(dates):
        raise ValueError("report days must be chronological")
    # Fail early before a long replay if any required archive is absent.
    for d in source["days"]:
        for kind in (d["tape_kind"],"klines","bookDepth"):
            path=location(root,source["symbol"],d["day"],kind)[0]
            if not path.is_file() or not path.with_name(path.name+".CHECKSUM").is_file():
                raise ValueError(f"missing required archive or checksum: {path}")
    days=[];all_rows=[];portfolio=defaultdict(list);portfolio_rows=defaultdict(list)
    for d in source["days"]:
        day=d["day"];notify("Verifying and replaying "+day)
        inspector.source.cache_clear()
        tape,bars,bad,books,bt,cvd=inspector.source(0,day)
        start=start_ms(day);end=start+86400000
        rows=[]
        for i,row in enumerate(d["ledger"]):
            c=row["candidate"];trigger=c["trigger_ts"]*1000
            e=evidence(tape,books,bt,bad,trigger,start,cfg);e["session_cvd"]=cvd.get(trigger)
            ref=outcome(tape,c,bad,end,cfg)
            if e!=row["evidence"] or ref!=row["reference"]:
                raise ValueError(f"{day} candidate {i+1}: evidence or original outcome mismatch")
            gates={p:eligible(p,c,e,cfg) for p in entry_policies}
            decisions={p:d["policies"][p]["decisions"][i]["disposition"] for p in entry_policies}
            results={"fixed_2r":ref}
            if any(v is None for v in gates.values()):
                for mode in EXITS[1:]:
                    results[mode]=alternative(tape,bars,bad,c,ref,cfg,mode)
            diagnostic=post_stop(tape,bad,c,ref,cfg) if any(v=="admitted" for v in decisions.values()) else None
            hour=datetime.fromtimestamp(trigger/1000,timezone.utc).hour//4*4
            rows.append(dict(index=i,candidate_id=i+1,day=day,trigger_ms=trigger,
                             model=c["model"],zone=c["zone"],regime=c["regime"],side=c["side"],
                             utc_4h=f"{hour:02d}–{hour+4:02d}",entry_gates=gates,entry_decisions=decisions,
                             outcomes=results,post_stop=diagnostic))
        daily={}
        for p in entry_policies:
            daily[p]={}
            for mode in EXITS:
                res,admitted,trades=reschedule(rows,p,mode,cfg)
                if mode=="fixed_2r" and (res["decisions"]!=d["policies"][p]["decisions"] or
                     res["metrics"]["base"]!=d["policies"][p]["metrics"] or
                     res["metrics"]["stress"]!=d["policies"][p]["stress_metrics"]):
                    raise ValueError("baseline reschedule does not reproduce original policy")
                daily[p][mode]=res
                portfolio[p,mode].extend(trades);portfolio_rows[p,mode].extend(admitted)
        days.append(dict(day=day,source_hashes=d["source_hashes"],rows=rows,policies=daily))
        all_rows.extend(rows)
        notify(f"Completed {day}: {len(rows)} candidates")
    inspector.source.cache_clear()
    summary={}
    for p in entry_policies:
        summary[p]={}
        for mode in EXITS:
            ts=portfolio[p,mode];rs=portfolio_rows[p,mode]
            summary[p][mode]=dict(rescheduled=metrics(ts,cfg),groups=groups(rs,ts,cfg),
                                  paired=pair_report(all_rows,p,mode,cfg),
                                  positive_days=sum((d["policies"][p][mode]["metrics"]["base"]["net_points"] or 0)>0 for d in days),
                                  active_days=sum(d["policies"][p][mode]["metrics"]["base"]["complete"]>0 for d in days))
        diag=[x["post_stop"] for x in all_rows if x["entry_decisions"][p]=="admitted" and x["post_stop"] is not None]
        summary[p]["post_stop"]=dict(total=len(diag),complete=sum(x["status"]=="complete" for x in diag),
                                     censored=sum(x["status"]=="censored" for x in diag),
                                     observed_original_target=sum(x["original_target_reached"] is True for x in diag),
                                     observed_entry_recovery=sum(x["entry_recovered"] is True for x in diag),
                                     unknown_target=sum(x["original_target_reached"] is None for x in diag))
    if file_sha256(report)!=report_hash:
        raise ValueError("source report changed during research")
    return dict(version=VERSION,source_report_sha256=report_hash,
                research_code_sha256=hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n",b"\n")).hexdigest(),
                source_revision=source["revision"],symbol=source["symbol"],settings=cfg,
                entry_policies=list(entry_policies),exit_rules=RULES,summary=summary,days=days,
                execution_enabled=False,live_trading_ready=False,live_probability=None,
                limitations=["Exploratory only; no policy selection or promotion. Previously inspected dates are not holdout.",
                             "Reference trade prints, not executable quotes. Stops cross at observed print, limits capped at level.",
                             "Fixed round-trip points cost prorated by quantity; no fixed ticket fees, funding, fill latency, or queue model for exits.",
                             "Stress is cost repricing on identical paths and admissions, not a new simulation.",
                             "Pair comparisons on common completed original admissions can overlap; rescheduled metrics use one position per UTC day.",
                             "Censored paths are not scored, even if a partial leg was realized. No synthetic recovery through data gaps.",
                             "Post-stop analysis observes the original horizon; it is not a re-entry simulation."])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",required=True)
    p.add_argument("--report",required=True)
    p.add_argument("--entry-policy",action="append",choices=POLICIES,help="Repeat for multiple entry policies; default delta")
    p.add_argument("--out",required=True)
    a=p.parse_args();dest=Path(a.out)
    try:
        if dest.exists() or dest.is_symlink():
            raise ValueError("output already exists; never overwrite research artifacts")
        result=run(a.root,a.report,a.entry_policy or ["delta"],lambda s:print(s,flush=True))
        dest.parent.mkdir(parents=True,exist_ok=True)
        write_exclusive(dest,result)
        for policy in result["entry_policies"]:
            print(policy,flush=True)
            for name in EXITS:
                v=result["summary"][policy][name]
                m=v["rescheduled"]["base"];s=v["rescheduled"]["stress"]
                print(f"  {name:25} completed={m['complete']:5} net={m['net_points']} stress={s['net_points']} paired_delta={v['paired']['net_difference']:.4f}",flush=True)
    except (ValueError,OSError,KeyError,ArithmeticError) as exc:
        p.error(str(exc))


if __name__=="__main__":
    main()
