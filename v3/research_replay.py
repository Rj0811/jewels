"""Replay recorded market events without orders or future data."""
import argparse
import json
from collections import Counter
from audit import audit
from journal import Journal
from pipeline import Pipeline
from validate import validate
import math

def replay(path,symbol,tick,*,cadence=5,cutoff=None,cost_points=None):
    if cadence<=0:
        raise ValueError("invalid cadence")
    if (cutoff is None)!=(cost_points is None):
        raise ValueError("cutoff and cost_points must be supplied together")
    if cutoff is not None and (not math.isfinite(cutoff) or not math.isfinite(cost_points) or cost_points<0):
        raise ValueError("invalid evaluation settings")
    evaluation_events=[]
    quality=audit(path,symbol)
    if not quality["basic_quality_check"]:
        return dict(eligible=False,audit=quality,execution_enabled=False)
    pipeline=Pipeline(symbol,tick)
    reasons=Counter()
    models=Counter()
    readiness=Counter()
    readiness_checked=Counter()
    candidates=[]
    seen=set()
    last=None
    snapshots=0
    with Journal(path) as journal:
        for event in journal.replay(symbol):
            if event["kind"] not in ("trade","book","quote","bar","feed_reset"):
                continue
            pipeline.ingest(event)
            if cutoff is not None and event['kind'] in ('book','quote','feed_reset'):
                evaluation_events.append(event)
            now=event["observed_ts"]
            if event["kind"]=="feed_reset":
                last=None
                continue
            if last is not None and now-last<cadence:
                continue
            last=now
            snapshot=pipeline.snapshot()
            snapshots+=1
            for key,value in snapshot.get("readiness",{}).items():
                if isinstance(value,bool):
                    readiness_checked[key]+=1
                    readiness[key]+=int(value)
            for reason in snapshot.get("reasons",[]) or [snapshot.get("reason","unspecified")]:
                reasons[str(reason)]+=1
            candidate=snapshot.get("candidate")
            if candidate:
                key=(candidate["model"],candidate["side"],candidate["trigger_ts"])
                if key not in seen:
                    seen.add(key)
                    candidates.append(candidate)
                    if cutoff is not None:
                        evaluation_events.append(dict(kind='candidate',observed_ts=now,payload=candidate))
                    models[candidate["model"]]+=1
    report=dict(eligible=True,audit=quality,snapshots=snapshots,reasons=dict(reasons),
                readiness={key:{"passed":readiness[key],"checked":n} for key,n in readiness_checked.items()},
                models=dict(models),candidates=candidates,live_probability=None,execution_enabled=False)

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
    a=p.parse_args()
    result=replay(a.db,a.symbol,a.tick,cutoff=a.cutoff,cost_points=a.cost_points)
    print(json.dumps(result,indent=2,allow_nan=False))
    raise SystemExit(0 if result["eligible"] else 1)

if __name__=="__main__":
    main()
