"""Chronological validation of fixed signal-quality score buckets (research only)."""
import argparse
from contextlib import closing
from collections import Counter,defaultdict
import json
import math
import os
from pathlib import Path
import sqlite3
from statistics import mean
import tempfile

from execution_feasibility import candidate_valid
from production_status import count, finite, flag_contract, read_object
from signal_quality import VERSION, recorded, verified, absent
from statistics_engine import replay
from walk_forward import _quote
from clock import market_time

MODE="offline_quality_validation"
MAX_CANDIDATES=2000
MAX_BYTES=12*1024*1024
BUCKETS=("0-<20","20-<40","40-<60","60-<80","80-100","unscored")
COMPLETE={"target","stop","timeout"}
EVALUATED=COMPLETE|{"censored"}
STATES=EVALUATED|{"invalid","purged_boundary","skipped_overlap"}


def validate_settings(s):
    if not isinstance(s,dict) or set(s)!={"start","cutoff","end","horizon","max_gap","cost_points","min_complete","max_censor_rate"}:
        raise ValueError("explicit validation settings required")
    a,b,c=(s[k] for k in ("start","cutoff","end"))
    if (not all(finite(s[k]) for k in ("start","cutoff","end","horizon","max_gap","cost_points","max_censor_rate"))
        or not 0<a<b<c or c-a>31*86400 or not 0<s["horizon"]<=3600 or not 0<s["max_gap"]<=5
        or min(b-a,c-b)<=s["horizon"]+2*s["max_gap"] or s["cost_points"]<0
        or not 0<=s["max_censor_rate"]<1 or type(s["min_complete"])!=int or not 1<=s["min_complete"]<=MAX_CANDIDATES):
        raise ValueError("invalid time split, horizon, cost or evidence settings")
    return s


def bucket(q):
    return BUCKETS[min(4,int(q["score"]//20))] if q["status"]=="scored" else "unscored"


def outcome(db,symbol,seq,p,t,deadline,settings):
    """Subsequent quotes only; reset, stale source time or discontinuity censors."""
    gap=settings["max_gap"]
    def quotes():
        last=t;last_market=None;last_source=None
        for kind,market,obs,raw in db.execute("SELECT kind,exchange_ts,observed_ts,payload FROM events "
                "WHERE symbol=? AND seq>? AND kind IN ('book','quote','feed_reset') ORDER BY seq",(symbol,seq)):
            if obs>deadline or kind=="feed_reset":return
            if obs==t and last==t:continue
            if not finite(obs) or not finite(market) or not 0<obs-last<=gap or market<=t:return
            try:
                payload=json.loads(raw);source=payload.get("source_exchange_ts",market)
                if (not finite(source) or market_time(source,obs)["effective_ts"]!=market
                    or (last_market is not None and not 0<market-last_market<=gap)
                    or (last_source is not None and not 0<source-last_source<=gap)):return
                q=_quote(dict(kind=kind,payload=payload,exchange_ts=market,observed_ts=obs),gap)
                if not q["bid"]:return
            except (ValueError,TypeError,KeyError,ArithmeticError,AttributeError):return
            last,last_market,last_source=obs,market,source
            yield q
    return replay(dict(p,observed_ts=t),quotes(),horizon=settings["horizon"],
                  max_gap=gap,cost_points=settings["cost_points"])


def metrics(rows,s):
    n=Counter(r["status"] for r in rows);complete=[r for r in rows if r["status"] in COMPLETE]
    attempted=len(complete)+n["censored"]
    censor_rate=n["censored"]/attempted if attempted else None
    return dict(candidates=len(rows),attempted=attempted,complete=len(complete),censored=n["censored"],
                purged_boundary=n["purged_boundary"],skipped_overlap=n["skipped_overlap"],invalid=n["invalid"],
                targets=n["target"],stops=n["stop"],timeouts=n["timeout"],censor_rate=censor_rate,
                sample_minimum_met=len(complete)>=s["min_complete"],
                evidence_minimum_met=len(complete)>=s["min_complete"] and censor_rate is not None and censor_rate<=s["max_censor_rate"],
                observed_target_rate=n["target"]/len(complete) if complete else None,
                mean_net_points=mean(r["net_points"] for r in complete) if complete else None,
                positive_net=sum(r["net_points"]>0 for r in complete))


def summarize(rows,s):
    out={}
    for part in ("development","holdout"):
        subset=[r for r in rows if r["partition"]==part]
        groups=defaultdict(list)
        for r in subset:groups[r["model"]].append(r)
        def bins(rs):return {b:metrics([r for r in rs if bucket(r["quality"])==b],s) for b in BUCKETS}
        out[part]=dict(overall=metrics(subset,s),scored_candidates=sum(r["quality"]["status"]=="scored" for r in subset),
                       buckets=bins(subset),models={k:bins(v) for k,v in sorted(groups.items())})
    return out


def run(path,symbol,settings):
    s=validate_settings(settings)
    if not isinstance(symbol,str) or not symbol.strip():raise ValueError("invalid symbol")
    rows=[];seen=set();duplicates=0;last=0;next_start=s["start"]
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:raise ValueError("database integrity failed")
        prefix=db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE symbol=?",(symbol,)).fetchone()[0]
        candidates=db.execute("SELECT seq,observed_ts,payload FROM events WHERE symbol=? AND kind='candidate' "
                "AND observed_ts>=? AND observed_ts<? ORDER BY seq LIMIT ?",(symbol,s["start"],s["end"],MAX_CANDIDATES+1)).fetchall()
        if len(candidates)>MAX_CANDIDATES:raise ValueError("candidate limit exceeded; narrow window")
        for seq,t,raw in candidates:
            if not finite(t) or t<last:raise ValueError("candidate observation order invalid")
            last=t;p=json.loads(raw)
            if not isinstance(p,dict):p={}
            valid=candidate_valid(p,t)
            key=(p["model"],p["side"],p["trigger_ts"]) if valid else None
            if valid and key in seen:duplicates+=1;continue
            if valid:seen.add(key)
            part="development" if t<s["cutoff"] else "holdout"
            end=s["cutoff"] if part=="development" else s["end"]
            deadline=t+s["horizon"]+2*s["max_gap"]
            quality=recorded(db,symbol,seq,t,p) if valid else absent("invalid_candidate")
            r=dict(seq=seq,observed_ts=t,partition=part,model=p["model"] if valid else "unknown",
                   candidate={k:p[k] for k in ("model","side","trigger_ts","observed_ts","entry_reference","target_reference","stop_reference")} if valid else None,
                   quality=quality,label_available_ts=deadline,status="invalid",net_points=None,exit_ts=None)
            if valid:
                if deadline>=end:r["status"]="purged_boundary"
                elif t<next_start:r["status"]="skipped_overlap"
                else:
                    next_start=deadline
                    result=outcome(db,symbol,seq,p,t,deadline,s)
                    r.update(status=result["status"],net_points=result["net_points"],exit_ts=result["exit_ts"])
            rows.append(r)
    return dict(schema_version=1,mode=MODE,symbol=symbol,score_version=VERSION,settings=s,
                through_seq=prefix,duplicate_records=duplicates,rows=rows,summary=summarize(rows,s),
                policy_fitted=False,execution_enabled=False,live_probability=None,live_trading_ready=False,completeness_verified=False)


def read_report(path,symbol):
    unavailable=dict(status="unavailable",execution_enabled=False)
    if path is None:return dict(unavailable,status="not_configured")
    path=Path(path)
    if not path.exists() and not path.is_symlink():return dict(unavailable,status="missing")
    try:
        r=read_object(path,max_bytes=MAX_BYTES);flag_contract(r,MODE,symbol)
        s=validate_settings(r["settings"])
        if (r["policy_fitted"] is not False or r["completeness_verified"] is not False or r["score_version"]!=VERSION
            or not count(r["through_seq"]) or not count(r["duplicate_records"]) or len(r["rows"])+r["duplicate_records"]>MAX_CANDIDATES):raise ValueError
        last_seq=0;last_t=0;next_start=s["start"];seen=set()
        for row in r["rows"]:
            seq,t,state=row["seq"],row["observed_ts"],row["status"];c=row["candidate"];q=row["quality"]
            if (not count(seq) or not last_seq<seq<=r["through_seq"] or not finite(t) or t<last_t
                or not s["start"]<=t<s["end"] or state not in STATES):raise ValueError
            last_seq,last_t=seq,t
            part="development" if t<s["cutoff"] else "holdout"
            end=s["cutoff"] if part=="development" else s["end"];deadline=t+s["horizon"]+2*s["max_gap"]
            if row["partition"]!=part or row["label_available_ts"]!=deadline:raise ValueError
            if c is None:
                if state!="invalid" or row["model"]!="unknown" or q!=absent("invalid_candidate"):raise ValueError
            else:
                if not candidate_valid(c,t) or row["model"]!=c["model"]:raise ValueError
                key=(c["model"],c["side"],c["trigger_ts"])
                if key in seen:raise ValueError
                seen.add(key)
                if q["status"]=="scored":
                    if verified(q,c)!=q or not 0<=q["score"]<=100:raise ValueError
                elif not isinstance(q.get("reason"),str) or q!=absent(q["reason"]):raise ValueError
                expected="purged_boundary" if deadline>=end else "skipped_overlap" if t<next_start else None
                if expected is not None:
                    if state!=expected:raise ValueError
                else:
                    if state not in EVALUATED:raise ValueError
                    next_start=deadline
            if state in COMPLETE:
                if not finite(row["net_points"]) or not finite(row["exit_ts"]) or not t<row["exit_ts"]<=deadline:raise ValueError
            elif row["net_points"] is not None or row["exit_ts"] is not None:raise ValueError
        if summarize(r["rows"],s)!=r["summary"]:raise ValueError
        return dict(status="ready",settings=s,summary=r["summary"],score_version=VERSION,
                    duplicate_records=r["duplicate_records"],through_seq=r["through_seq"],execution_enabled=False)
    except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError,OSError):
        return unavailable


def main():
    p=argparse.ArgumentParser(description=__doc__)
    src=p.add_mutually_exclusive_group(required=True);src.add_argument("--config");src.add_argument("--db")
    p.add_argument("--symbol",default="XAUTUSD");p.add_argument("--out")
    for k in ("start","cutoff","end","cost-points"):p.add_argument("--"+k,required=True,type=float)
    p.add_argument("--horizon",type=float,default=3600);p.add_argument("--max-gap",type=float,default=5)
    p.add_argument("--min-complete",type=int,default=30);p.add_argument("--max-censor-rate",type=float,default=.1)
    a=p.parse_args()
    try:
        if a.config:
            from automation_config import load
            c=load(a.config);path=c["recording"]["db"];symbol=c["symbol"]
            if a.symbol!="XAUTUSD":raise ValueError("config supplies symbol")
            out=Path(a.out) if a.out else c["work_dir"]/"quality-validation.json"
        else:
            if not a.out:raise ValueError("--db requires --out")
            path,symbol,out=a.db,a.symbol,Path(a.out)
        if out.exists() or out.is_symlink():raise ValueError("choose a new output path")
        s={k:getattr(a,k) for k in ("start","cutoff","end","horizon","max_gap","cost_points","min_complete","max_censor_rate")}
        r=run(path,symbol,s);raw=json.dumps(r,allow_nan=False,separators=(",",":"))
        if len(raw.encode())>MAX_BYTES:raise ValueError("report exceeds size cap")
        with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=out.parent,delete=False) as f:
            temp=Path(f.name)
            try:f.write(raw)
            except BaseException:
                f.close();temp.unlink(missing_ok=True);raise
        try:os.link(temp,out)
        finally:temp.unlink(missing_ok=True)
        print(json.dumps(r["summary"]))
    except (OSError,ValueError,TypeError,KeyError,ArithmeticError,sqlite3.Error) as e:p.error(str(e))


if __name__=="__main__":main()
