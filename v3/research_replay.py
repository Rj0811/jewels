"""Replay recorded market events without orders or future data."""
import argparse
import json
from collections import Counter
from audit import audit_connection
from contextlib import closing
from pathlib import Path
import sqlite3
from pipeline import Pipeline
from validate import validate
import math
from regime_attribution import capture
from regime import classify

def replay(path,symbol,tick,*,cadence=5,cutoff=None,cost_points=None,segments=False):
    uri=Path(path).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True)) as db:
        db.execute("BEGIN")
        return replay_connection(db,symbol,tick,cadence=cadence,cutoff=cutoff,
                                 cost_points=cost_points,segments=segments)

def replay_connection(db,symbol,tick,*,cadence=5,cutoff=None,cost_points=None,segments=False,comparisons=False,regime_tracking=False,rejection_tracking=False,strategy_settings=None,parameter_variants=None):
    """Generate causal candidates using the caller's pinned read transaction."""
    if parameter_variants is not None and comparisons:
        raise ValueError("parameter study and ablation must be separate")
    if rejection_tracking and not comparisons:
        raise ValueError("rejection tracking requires offline comparisons")
    if not math.isfinite(tick) or tick<=0:
        raise ValueError("invalid tick")
    if not math.isfinite(cadence) or cadence<=0:
        raise ValueError("invalid cadence")
    if (cutoff is None)!=(cost_points is None):
        raise ValueError("cutoff and cost_points must be supplied together")
    if cutoff is not None and (not math.isfinite(cutoff) or not math.isfinite(cost_points) or cost_points<0):
        raise ValueError("invalid evaluation settings")
    quality=audit_connection(db,symbol)
    if not segments:
        if not quality["basic_quality_check"]:
            return dict(eligible=False,audit=quality,execution_enabled=False)
        return _replay_range(db,symbol,tick,quality,0,None,cadence,cutoff,cost_points,comparisons=comparisons,regime_tracking=regime_tracking,rejection_tracking=rejection_tracking,strategy_settings=strategy_settings,parameter_variants=parameter_variants)

    # Reset boundaries are explicit journal events, never inferred from gaps.
    # Do not waive any other integrity failure, even between segments.
    result=dict(eligible=False,audit=quality,segments=[],live_probability=None,
                completeness_verified=False,execution_enabled=False)
    if not quality["sqlite_ok"] or set(quality["issues"])-{"unexpected_reset"}:
        return result
    bounds=db.execute("SELECT MIN(seq),MAX(seq) FROM events WHERE symbol=?",(symbol,)).fetchone()
    if bounds[0] is None:
        return result
    first,last=bounds
    starts=[first]+[seq for (seq,) in db.execute(
        "SELECT seq FROM events WHERE symbol=? AND kind='feed_reset' AND seq>? ORDER BY seq",
        (symbol,first))]
    for start,end in zip(starts,starts[1:]+[last+1]):
        q=audit_connection(db,symbol,start_seq=start,end_seq=end-1,segment=True)
        segment=dict(start_seq=start,end_seq=end-1,eligible=False,audit=q,execution_enabled=False)
        if q["basic_quality_check"]:
            segment.update(_replay_range(db,symbol,tick,q,start,end-1,cadence,cutoff,cost_points,comparisons=comparisons,regime_tracking=regime_tracking,rejection_tracking=rejection_tracking,strategy_settings=strategy_settings,parameter_variants=parameter_variants))
        result["segments"].append(segment)
    result["eligible"]=any(s["eligible"] for s in result["segments"])
    result["eligible_segments"]=sum(s["eligible"] for s in result["segments"])
    return result

def _events(db,symbol,start,end):
    if end is None:
        end=db.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
    for seq,kind,ets,ots,sid,raw,version in db.execute(
        "SELECT seq,kind,exchange_ts,observed_ts,source_id,payload,schema_version FROM events "
        "WHERE symbol=? AND seq>=? AND seq<=? ORDER BY seq",(symbol,start,end)):
        yield dict(seq=seq,symbol=symbol,kind=kind,exchange_ts=ets,observed_ts=ots,
                   source_id=sid,payload=json.loads(raw),schema_version=version)

def _replay_range(db,symbol,tick,quality,start,end,cadence,cutoff,cost_points,*,comparisons=False,regime_tracking=False,rejection_tracking=False,strategy_settings=None,parameter_variants=None):
    evaluation_events=[]
    pipeline=Pipeline(symbol,tick,**(strategy_settings or {}))
    reasons=Counter()
    models=Counter()
    readiness=Counter()
    readiness_checked=Counter()
    candidates=[]
    seen=set()
    last=None
    snapshots=0
    regime_observations=[]
    if comparisons:
        from research_policies import POLICIES
        alternatives={name:[] for name in POLICIES if name!="full"}
        alternative_seen={name:set() for name in alternatives}
    if rejection_tracking:
        from research_policies import ABLATIONS
        rejection_observations=[]
        missed={name:[] for name in ABLATIONS}
    if parameter_variants is not None:
        parameter_candidates={name:[] for name in parameter_variants}
        parameter_seen={name:set() for name in parameter_variants}
    for event in _events(db,symbol,start,end):
        if event["kind"] not in ("trade","book","quote","bar","feed_reset"):
            continue
        try:
            pipeline.ingest(event)
        except (KeyError,TypeError,ValueError,OverflowError) as exc:
            return dict(eligible=False,audit=quality,replay_error=str(exc),
                        failed_seq=event["seq"],execution_enabled=False)
        if cutoff is not None and event['kind'] in ('book','quote','feed_reset'):
            evaluation_events.append(event)
        now=event["observed_ts"]
        if event["kind"]=="feed_reset":
            last=None
            continue
        if last is not None and now-last<cadence:
            continue
        last=now
        snapshot=(pipeline.parameter_snapshot(parameter_variants) if parameter_variants is not None
                  else pipeline.research_snapshot() if comparisons else pipeline.snapshot())
        snapshots+=1
        # On offline tracked snapshots, closed candles can establish a regime
        # even when the trade profile is still warming up. Never create a signal.
        context_snapshot=snapshot
        bars=getattr(pipeline,"bars",None)
        if regime_tracking and "regime" not in snapshot and bars is not None:
            context_snapshot={"regime":classify(bars[60],now)}
        context=capture(context_snapshot,now,getattr(pipeline,"last_regime_bar",None))
        if regime_tracking:
            regime_observations.append(context)
        for key,value in snapshot.get("readiness",{}).items():
            if isinstance(value,bool):
                readiness_checked[key]+=1
                readiness[key]+=int(value)
        for reason in snapshot.get("reasons",[]) or [snapshot.get("reason","unspecified")]:
            reasons[str(reason)]+=1
        if parameter_variants is not None:
            for name,c in snapshot.get("parameter_candidates",{}).items():
                if c is None:
                    continue
                key=(c["model"],c["side"],c["trigger_ts"])
                if key not in parameter_seen[name]:
                    parameter_seen[name].add(key)
                    parameter_candidates[name].append(dict(c,regime_context=dict(context)))
        candidate=snapshot.get("candidate")
        if rejection_tracking:
            alt_candidates=snapshot.get("comparison_candidates",{})
            reason=None if candidate else str((snapshot.get("reasons") or [snapshot.get("reason","unspecified")])[0])
            rejection_observations.append(dict(ts=now,full_candidate=candidate is not None,
                comparison_reached="comparison_candidates" in snapshot,reason=reason,
                recovered=[name for name in ABLATIONS if not candidate and alt_candidates.get(name) is not None]))
        if comparisons:
            for name,alt in snapshot.get("comparison_candidates",{}).items():
                if alt is None:
                    continue
                key=(alt["model"],alt["side"],alt["trigger_ts"])
                if key not in alternative_seen[name]:
                    alternative_seen[name].add(key)
                    alternative=dict(alt,regime_context=dict(context))
                    alternatives[name].append(alternative)
                    # First alternative opportunity, while the FULL strategy is
                    # absent at this snapshot and has not emitted this trigger
                    # earlier in this segment. Never use future acceptance.
                    if rejection_tracking and name in missed and candidate is None and key not in seen:
                        missed[name].append(dict(alternative,rejection_reason=reason))
        if candidate:
            key=(candidate["model"],candidate["side"],candidate["trigger_ts"])
            if key not in seen:
                seen.add(key)
                candidate=dict(candidate,regime_context=dict(context))
                candidates.append(candidate)
                if cutoff is not None:
                    evaluation_events.append(dict(kind='candidate',observed_ts=now,payload=candidate))
                models[candidate["model"]]+=1
    report=dict(eligible=True,audit=quality,snapshots=snapshots,reasons=dict(reasons),
                readiness={key:{"passed":readiness[key],"checked":n} for key,n in readiness_checked.items()},
                models=dict(models),candidates=candidates,live_probability=None,execution_enabled=False)

    if regime_tracking:
        report["regime_observations"]=regime_observations
    if comparisons:
        report["comparison_candidates"]=alternatives
    if rejection_tracking:
        report["rejection_observations"]=rejection_observations
        report["missed_candidates"]=missed
    if parameter_variants is not None:
        report["parameter_candidates"]=parameter_candidates
    if cutoff is not None:
        report['evaluation']=validate(evaluation_events,cutoff=cutoff,cost_points=cost_points)
    return report

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--db",required=True)
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--tick",type=float,required=True)
    p.add_argument('--cutoff',type=float)
    p.add_argument('--cost-points',type=float)
    p.add_argument('--segments',action='store_true',help='Research each reset-delimited segment independently')
    a=p.parse_args()
    result=replay(a.db,a.symbol,a.tick,cutoff=a.cutoff,cost_points=a.cost_points,segments=a.segments)
    print(json.dumps(result,indent=2,allow_nan=False))
    raise SystemExit(0 if result["eligible"] else 1)

if __name__=="__main__":
    main()
