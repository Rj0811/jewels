"""Independent historical context comparison and prospective research campaign.

Uses the existing non-overlapping schedule and simulated quote outcomes.
Never consumed by strategy governance, order or paper execution.
"""
import argparse
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from statistics import mean
import time

import adaptive_qualification as aq
import adaptive_shadow as shadow
import market_context as mc
import opportunity_review as review
from journal import writer_lease
from production_status import finite, count, read_object
from research_runner import write_json
from strategy_governance import quote_health
from structure_analytics import COMPLETE

MODE="market_context_qualification_v1"
FORWARD_MODE="market_context_forward_v1"
REPORT="context-qualification.json"
STATE="context-forward.json"
HISTORY="context-qualification-history"
FORWARD_HISTORY="context-forward-history"
MAX_BYTES=16*1024*1024
MIN_KNOWN=.8
MAX_AGE=7*86400
PASS="eligible_for_context_forward_review"
FORWARD_PASS="completed_context_research_review"
# This private collector policy is not evaluated or promoted; the shared
# collector only records the common schedule and quote outcomes.
COLLECTOR_POLICY="aligned_5m_and_15m"
PLAN=dict(aq.PLAN,context_version=mc.VERSION,minimum_known_fraction=MIN_KNOWN,
          require_versioned_context=True,policies=list(mc.POLICIES))
ERRORS=(OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError,sqlite3.Error)


def flags():
    return dict(execution_enabled=False,automatic_promotion=False,live_probability=None,completeness_verified=False)


def safe_paths(c):
    root=Path(c["work_dir"])
    if root.is_symlink():raise ValueError("unsafe context root")
    root.mkdir(parents=True,exist_ok=True)
    protected=[Path(str(c[k]["db"])+suffix) for k in ("recording","paper") if c.get(k)
               for suffix in ("","-wal","-shm","-journal")]
    for name in (REPORT,STATE,HISTORY,FORWARD_HISTORY,"context-research.writer-lock.sqlite"):
        p=root/name
        if p.is_symlink() or any(p.resolve()==j.resolve() or (p.exists() and j.exists() and p.samefile(j)) for j in protected):
            raise ValueError("unsafe context output")
    return root


def sample(part,cost):
    out=aq.common_sample(part,cost)
    # Same tie-breaking and horizon reservation as common_sample. The first
    # discovery candidate at a receipt is the only row that may be selected.
    lookup={}
    for r in sorted((x for x in part["rows"] if x["source"]=="discovery"),
                    key=lambda r:(r["recorded_ts"],r["seq"],r["candidate"]["model"],r["candidate"]["side"])):
        lookup.setdefault((r["recorded_ts"],r["seq"]),r["candidate"])
    for r in out["rows"]:
        p=lookup[(r["ts"],r["seq"])]
        r.update(model=p["model"],side=p["side"],context=mc.candidate_context(p,r["ts"]))
    return out


def validate_sample(s,lo,hi):
    aq.validate_sample(s,lo,hi)
    for r in s["rows"]:
        if not isinstance(r["model"],str) or not r["model"] or r["side"] not in ("BUY","SELL"):
            raise ValueError("invalid context observation")
        if r["context"] is not None:mc.validate_context(r["context"],r["ts"])
    return s


def known(policy,ctx):
    if ctx is None:return False
    if policy=="context_htf_aligned":
        return all(ctx["biases"][f]!="unknown" for f in ("15m","1h"))
    if policy=="context_all_higher_aligned":
        return all(ctx["biases"][f]!="unknown" for f in ("5m","15m","1h"))
    if policy=="context_trend_aligned":return ctx["regime"]!="unknown"
    if policy=="context_non_expansion":return ctx["volatility"]!="unknown"
    if policy=="context_depth_aligned":return ctx["liquidity"]!="unknown"
    if policy=="context_spread_not_wide":return ctx["spread"]!="unknown"
    if policy=="context_htf_and_depth_aligned":
        return known("context_htf_aligned",ctx) and known("context_depth_aligned",ctx)
    return policy.startswith("context_utc_")


def evaluate(s,policy):
    rows=s["rows"]
    enriched=[dict(r,features=mc.features(r,r["context"])) for r in rows]
    out=aq.evaluate(dict(rows=enriched),policy)
    out["versioned_context_fraction"]=aq.ratio(sum(r["context"] is not None for r in rows),len(rows))
    out["known_context_fraction"]=aq.ratio(sum(known(policy,r["context"]) for r in rows),len(rows))
    out["gates"]["versioned_context"]=out["versioned_context_fraction"]==1
    out["gates"]["known_context"]=out["known_context_fraction"] is not None and out["known_context_fraction"]>=MIN_KNOWN
    out["passes"]=all(out["gates"].values())
    return out


def breakdown(s):
    """Development-only diagnostic groups. No ranking or cross-grid tuning."""
    buckets=defaultdict(list)
    for r in s["rows"]:
        dims=mc.groups(r,r["context"])
        for dimension,value in dims.items():
            buckets[(dimension,value)].append(r)
            if dimension not in ("model","side"):
                buckets[("model:"+dims["model"]+":"+dimension,value)].append(r)
    result={}
    for (dim,value),rows in sorted(buckets.items()):
        rs=[r["net_r"] for r in rows if r["status"] in COMPLETE]
        result.setdefault(dim,{})[value]=dict(total=len(rows),complete=len(rs),unresolved=len(rows)-len(rs),
                positive=sum(x>0 for x in rs),negative=sum(x<0 for x in rs),
                mean_net_r=mean(rs) if rs else None,sample_minimum_met=len(rs)>=aq.PLAN["min_complete"])
    return result


def select(dev):
    comparisons={p:evaluate(dev,p) for p in mc.POLICIES}
    eligible=[p for p,r in comparisons.items() if r["passes"]]
    choice=min(eligible,key=lambda p:(-comparisons[p]["paired_mean_delta_r"],p)) if eligible else None
    return choice,comparisons


def derive(dev,hold):
    choice,comparisons=select(dev)
    if choice is None:
        if hold is not None:raise ValueError("holdout must stay unevaluated without development choice")
        result=None;status="no_development_proposal"
    else:
        if hold is None:raise ValueError("missing selected context holdout")
        result=evaluate(hold,choice)
        status=PASS if result["passes"] else "holdout_rejected"
    return dict(status=status,selected_policy=choice,development=comparisons,holdout=result,
                development_context=breakdown(dev))


def qualify(source,symbol,*,source_path,source_fingerprint):
    review.validate_review(source,symbol)
    dev=sample(source["partitions"]["development"],source["cost_points"])
    choice,_=select(dev)
    hold=sample(source["partitions"]["holdout"],source["cost_points"]) if choice else None
    return validate_qualification(dict(schema_version=1,mode=MODE,symbol=symbol,plan=PLAN.copy(),
            source_sha256=aq.digest(source),source_end_seq=source["source_end_seq"],
            source_path=str(source_path),source_fingerprint=source_fingerprint,tick=source["tick"],
            cost_points=source["cost_points"],start_date=source["start_date"],cutoff_date=source["cutoff_date"],
            end_date_exclusive=source["end_date_exclusive"],retrospective_holdout=True,
            other_experiment_holdout_use_unverified=True,evidence=dict(development=dev,holdout=hold),
            **derive(dev,hold),**flags()),symbol)


def validate_flags(s,symbol,mode):
    if s["schema_version"]!=1 or s["mode"]!=mode or s["symbol"]!=symbol or any(k not in s or s[k] is not v for k,v in flags().items()):
        raise ValueError("invalid context research contract")


def validate_qualification(q,symbol):
    validate_flags(q,symbol,MODE)
    if (q["plan"]!=PLAN or not shadow.hex_digest(q["source_sha256"]) or not shadow.hex_digest(q["source_fingerprint"])
            or not count(q["source_end_seq"]) or q["source_end_seq"]==0 or not isinstance(q["source_path"],str)
            or not finite(q["tick"]) or q["tick"]<=0 or not finite(q["cost_points"]) or q["cost_points"]<0
            or q["retrospective_holdout"] is not True or q["other_experiment_holdout_use_unverified"] is not True):
        raise ValueError("invalid context qualification settings")
    lo,mid,hi=map(review.midnight,(q["start_date"],q["cutoff_date"],q["end_date_exclusive"]))
    if not lo<mid<hi or hi-lo>review.MAX_DAYS*86400:raise ValueError("invalid qualification dates")
    dev,hold=q["evidence"]["development"],q["evidence"]["holdout"]
    validate_sample(dev,lo,mid)
    if hold is not None:validate_sample(hold,mid,hi)
    if any(q[k]!=v for k,v in derive(dev,hold).items()):raise ValueError("context qualification metrics changed")
    return q


def publish(c,source):
    root=safe_paths(c);symbol=c["symbol"]
    review.validate_review(source,symbol)
    cfg=shadow.settings(c)
    if source["tick"]!=cfg["tick"] or source["cost_points"]!=cfg["cost_points"]:
        raise ValueError("historical context settings differ")
    with writer_lease(root/"context-research"):
        history=root/HISTORY;history.mkdir(exist_ok=True)
        dest=root/REPORT;sha=aq.digest(source);archive=history/(sha+".json")
        if dest.exists():validate_qualification(read_object(dest,max_bytes=MAX_BYTES),symbol)
        if archive.exists() or archive.is_symlink():
            prior=validate_qualification(read_object(archive,max_bytes=MAX_BYTES),symbol)
            if prior["source_sha256"]!=sha or prior["source_path"]!=cfg["source"]:
                raise ValueError("context archive conflict")
            if not dest.exists():write_json(dest,prior)
            return prior
        # No holdout evaluation before checking local reservations. This is
        # independent of other research experiments, not proof of unseen data.
        dev=sample(source["partitions"]["development"],source["cost_points"])
        choice,_=select(dev)
        cut,end=map(review.midnight,(source["cutoff_date"],source["end_date_exclusive"]))
        if choice:
            for p in history.glob("*.json"):
                prior=validate_qualification(read_object(p,max_bytes=MAX_BYTES),symbol)
                if prior["holdout"] is not None and max(cut,review.midnight(prior["cutoff_date"]))<min(end,review.midnight(prior["end_date_exclusive"])):
                    raise ValueError("context holdout already reserved")
        with closing(shadow.source_connection(c)) as db:
            db.execute("BEGIN")
            fp=shadow.fingerprint(db,symbol,source["source_end_seq"])
        r=qualify(source,symbol,source_path=cfg["source"],source_fingerprint=fp)
        write_json(archive,r);write_json(dest,r)
        return r


def qualification_projection(q):
    return {k:v for k,v in q.items() if k not in ("evidence","source_path","source_fingerprint")}


def collector_contract(c,q,now,head,fp):
    return dict(**shadow.settings(c),qualification_sha256=aq.digest(q),
                qualification_source_sha256=q["source_sha256"],qualification_source_end_seq=q["source_end_seq"],
                qualification_end_date=q["end_date_exclusive"],policy=COLLECTOR_POLICY,
                discovery_version=shadow.VERSION,plan=dict(aq.PLAN),start=now,end=now+shadow.DURATION,
                start_seq=head,start_fingerprint=fp,min_scan_fraction=shadow.MIN_SCAN_FRACTION,
                context_collector=FORWARD_MODE)


def validate_forward(s,symbol):
    validate_flags(s,symbol,FORWARD_MODE)
    q=validate_qualification(s["qualification"],symbol)
    w=shadow.validate_state(s["collector"],symbol);c=w["contract"]
    if (q["status"]!=PASS or s["selected_policy"]!=q["selected_policy"] or s["campaign_id"]!=w["campaign_id"]
            or c.get("context_collector")!=FORWARD_MODE or c["policy"]!=COLLECTOR_POLICY
            or c["qualification_sha256"]!=aq.digest(q) or c["qualification_source_sha256"]!=q["source_sha256"]
            or c["qualification_source_end_seq"]!=q["source_end_seq"] or c["qualification_end_date"]!=q["end_date_exclusive"]
            or c["source"]!=q["source_path"] or c["tick"]!=q["tick"] or c["cost_points"]!=q["cost_points"]
            or c["start"]>review.midnight(q["end_date_exclusive"])+MAX_AGE):
        raise ValueError("context campaign contract changed")
    validate_sample(sample(dict(start=c["start"],end=c["end"],rows=w["rows"]),c["cost_points"]),c["start"],c["end"])
    return s


def forward_projection(s):
    w=s["collector"];c=w["contract"]
    ss=sample(dict(start=c["start"],end=c["end"],rows=w["rows"]),c["cost_points"])
    m=evaluate(ss,s["selected_policy"])
    coverage=min(1,w["eligible_scan_count"]/(shadow.DURATION//60))
    passed=w["finalized"] and coverage>=shadow.MIN_SCAN_FRACTION and m["passes"]
    return dict(schema_version=1,mode=FORWARD_MODE,symbol=s["symbol"],campaign_id=s["campaign_id"],
                selected_policy=s["selected_policy"],status=FORWARD_PASS if passed else "completed_rejected" if w["finalized"] else "collecting",
                finalized=w["finalized"],start=c["start"],end=c["end"],checked_at=w["checked_at"],
                start_seq=c["start_seq"],cursor=w["cursor"],metrics=m,scan_fraction=coverage,
                scan_coverage_gate=coverage>=shadow.MIN_SCAN_FRACTION,scan_count=w["scan_count"],
                count_candidates=w["total_candidates"],skipped_overlap=w["skipped_overlap"],purged=w["purged"],
                **flags())


def start(c,*,now=None):
    root=safe_paths(c);symbol=c["symbol"]
    with writer_lease(root/"context-research"):
        path=root/STATE
        old=validate_forward(read_object(path,max_bytes=MAX_BYTES),symbol) if path.exists() else None
        if old and not old["collector"]["finalized"]:
            shadow.ensure_settings(old["collector"],c);return forward_projection(old)
        q=validate_qualification(read_object(root/REPORT,max_bytes=MAX_BYTES),symbol)
        if q["status"]!=PASS:raise ValueError("no passing historical context qualification")
        if old and aq.digest(q)==aq.digest(old["qualification"]):
            shadow.ensure_settings(old["collector"],c);return forward_projection(old)
        history=root/FORWARD_HISTORY;history.mkdir(exist_ok=True)
        for p in history.glob("*.json"):
            prior=validate_forward(read_object(p,max_bytes=MAX_BYTES),symbol)
            if aq.digest(prior["qualification"])==aq.digest(q):raise ValueError("context qualification already used")
        with closing(shadow.source_connection(c)) as db:
            db.execute("BEGIN");head,head_ts=shadow.head_at(db,symbol);now=shadow.source_now(now,head_ts)
            settings=shadow.settings(c)
            end=review.midnight(q["end_date_exclusive"])
            if (not end<=now<=end+MAX_AGE or (old and now<old["collector"]["checked_at"])
                    or settings["source"]!=q["source_path"] or settings["tick"]!=q["tick"] or settings["cost_points"]!=q["cost_points"]
                    or head<q["source_end_seq"] or shadow.fingerprint(db,symbol,q["source_end_seq"])!=q["source_fingerprint"]
                    or not quote_health(db,symbol,now)):
                raise ValueError("context evidence/source stale or incompatible")
            contract=collector_contract(c,q,now,head,shadow.fingerprint(db,symbol,head))
        s=validate_forward(dict(schema_version=1,mode=FORWARD_MODE,symbol=symbol,qualification=q,
                    collector=shadow.new_state(contract),campaign_id=aq.digest(contract),selected_policy=q["selected_policy"],**flags()),symbol)
        if old:
            archive=history/(old["campaign_id"]+".json")
            if archive.exists() and read_object(archive,max_bytes=MAX_BYTES)!=old:raise ValueError("context campaign archive conflict")
            if not archive.exists():write_json(archive,old)
        write_json(path,s)
        return forward_projection(s)


def update(c,*,now=None):
    root=safe_paths(c)
    with writer_lease(root/"context-research"):
        path=root/STATE;s=validate_forward(read_object(path,max_bytes=MAX_BYTES),c["symbol"])
        w=s["collector"];shadow.ensure_settings(w,c)
        if not w["finalized"]:
            with closing(shadow.source_connection(c)) as db:
                db.execute("BEGIN")
                shadow.advance_in_connection(db,c,w,now=now)
            validate_forward(s,c["symbol"]);write_json(path,s)
        return forward_projection(s)


def read_report(directory,symbol):
    result=dict(status="not_configured" if directory is None else "missing",qualification=None,forward=None,**flags())
    if directory is None:return result
    root=Path(directory)
    for name,key,validator,projector in ((REPORT,"qualification",validate_qualification,qualification_projection),
                                         (STATE,"forward",validate_forward,forward_projection)):
        p=root/name
        if not p.exists() and not p.is_symlink():continue
        try:result[key]=projector(validator(read_object(p,max_bytes=MAX_BYTES),symbol))
        except ERRORS:result[key]=dict(status="unavailable",**flags())
    result["status"]="available" if any(result[k] and result[k]["status"]!="unavailable" for k in ("qualification","forward")) else "unavailable" if any(result[k] for k in ("qualification","forward")) else "missing"
    return result


def daily(c,*,now=None):
    """Use the latest completed causal review, not a new search of holdouts."""
    now=time.time() if now is None else now
    root=Path(c["work_dir"]);path=root/review.REPORT_FILE
    if not path.exists():return dict(status="waiting_for_opportunity_review")
    current=read_report(root,c["symbol"])
    if (current["forward"] or {}).get("status") in ("collecting","unavailable"):
        return dict(status="context_forward_in_progress_or_unavailable")
    src=read_object(path,max_bytes=64*1024*1024)
    if not 0<=now-review.midnight(src["end_date_exclusive"])<=MAX_AGE:return dict(status="historical_context_window_stale")
    r=publish(c,src)
    return dict(status=r["status"],selected_policy=r["selected_policy"])


def main():
    from automation_config import load
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",required=True)
    g=p.add_mutually_exclusive_group(required=True)
    for option in ("qualify","start","update","watch","status"):g.add_argument("--"+option,action="store_true")
    a=p.parse_args()
    try:
        while True:
            c=load(a.config)
            if a.qualify:
                r=qualification_projection(publish(c,read_object(c["work_dir"]/review.REPORT_FILE,max_bytes=64*1024*1024)))
            elif a.start:r=start(c)
            elif a.status:r=read_report(c["work_dir"],c["symbol"])
            else:r=update(c)
            print(json.dumps(r,allow_nan=False),flush=True)
            if not a.watch or r["finalized"]:return
            time.sleep(60)
    except KeyboardInterrupt:return
    except ERRORS as exc:p.error(str(exc))


if __name__=="__main__":main()
