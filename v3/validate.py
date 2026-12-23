"""Offline chronological candidate evaluation; never submits orders."""
import argparse
import json
import math
import sqlite3
from pathlib import Path
from statistics import mean
from statistics_engine import replay,summarize

def validate(events,*,cutoff,cost_points,horizon=3600,max_gap=5,min_samples=100):
    if not all(math.isfinite(v) for v in (cutoff,cost_points,horizon,max_gap)) or cost_points<0 or horizon<=0 or max_gap<=0 or min_samples<1:
        raise ValueError('invalid validation settings')
    candidates=[]
    quotes=[]
    seen=set()
    for e in events:
        p=e["payload"]
        kind=e["kind"]
        if kind=="candidate":
            key=(p["model"],p["side"],p["trigger_ts"])
            if key not in seen:
                seen.add(key)
                candidates.append(p)
        elif kind=="feed_reset":
            quotes.append({"ts":e["observed_ts"],"bid":0,"ask":0})
        elif kind in ("book","quote"):
            try:
                bid,ask=(float(p["bid"]),float(p["ask"])) if kind=="quote" else (
                    max(float(v["price"]) for v in p["buy"] if float(v["size"])>0),
                    min(float(v["price"]) for v in p["sell"] if float(v["size"])>0))
                quotes.append({"ts":e["observed_ts"],"bid":bid,"ask":ask})
            except (ValueError,KeyError,TypeError):
                quotes.append({"ts":e["observed_ts"],"bid":0,"ask":0})
    groups={"development":[],"holdout":[]}
    next_start=0
    skipped_overlap=0
    skipped_boundary=0
    for c in candidates:
        start=c["observed_ts"]
        if start<next_start:
            skipped_overlap+=1
            continue
        # Fixed embargo prevents overlapping evaluation windows.
        next_start=start+horizon+2*max_gap
        if start<cutoff<=next_start:
            skipped_boundary+=1
            continue
        q=(v for v in quotes if start<v["ts"]<=next_start)
        result=replay(c,q,horizon=horizon,cost_points=cost_points,max_gap=max_gap)
        result["observed_ts"]=start
        groups["development" if start<cutoff else "holdout"].append(result)
    def report(rows):
        out=summarize(rows,min_samples)
        complete=[r for r in rows if r["status"]!="censored"]
        out["mean_mfe"]=mean(r["mfe"] for r in complete) if complete else None
        out["mean_mae"]=mean(r["mae"] for r in complete) if complete else None
        out["mean_target_elapsed_seconds"]=mean(r["exit_ts"]-r["observed_ts"] for r in complete if r["status"]=="target") if any(r["status"]=="target" for r in complete) else None
        return out
    return {"cutoff":cutoff,"cost_points":cost_points,"horizon":horizon,
            "recorded_unique_candidates":len(candidates),"skipped_overlap":skipped_overlap,"skipped_boundary":skipped_boundary,"live_probability":None,
            "partitions":{name:{"overall":report(rows),"models":{m:report([r for r in rows if r["model"]==m]) for m in sorted({r["model"] for r in rows})}} for name,rows in groups.items()}}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--db",required=True)
    p.add_argument("--symbol",required=True)
    p.add_argument("--cutoff",type=float,required=True,help="UTC epoch seconds, fixed before evaluation")
    p.add_argument("--cost-points",type=float,required=True)
    a=p.parse_args()
    with sqlite3.connect(Path(a.db).resolve().as_uri()+"?mode=ro",uri=True) as db:
        rows=db.execute("SELECT kind,observed_ts,payload FROM events WHERE symbol=? ORDER BY seq",(a.symbol,))
        events=[dict(kind=k,observed_ts=t,payload=json.loads(v)) for k,t,v in rows]
    print(json.dumps(validate(events,cutoff=a.cutoff,cost_points=a.cost_points),indent=2,allow_nan=False))
if __name__=="__main__":
    main()
