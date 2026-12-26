"""Paired discovery-exit qualification and independent forward research."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import json
import math
from pathlib import Path
from statistics import mean
import time

import adaptive_qualification as aq
import adaptive_shadow as shadow
import opportunity_review as review
import discovery_exit_replay as ex
from context_research import flags, validate_flags, ERRORS
from journal import writer_lease
from production_status import finite, count, read_object
from research_runner import write_json
from strategy_governance import quote_health

MODE="discovery_position_qualification_v1"
FORWARD_MODE="discovery_position_forward_v1"
REPORT="position-qualification.json";STATE="position-forward.json"
HISTORY="position-qualification-history";FORWARD_HISTORY="position-forward-history"
MAX_BYTES=16*1024*1024;MAX_AGE=7*86400
PASS="eligible_for_position_forward_review";FORWARD_PASS="completed_position_research_review"
BASELINE=ex.BASELINE;NAMES=tuple(ex.POLICIES)
PLAN=dict(min_pairs=30,min_days=3,max_unresolved=.10,min_delta_r=.02,
          extra_managed_stress_r=.10,min_positive_day_fraction=2/3,
          horizon_seconds=review.PURGE_SECONDS,policies=ex.PLAN,
          basis="fractional_unit_executable_quote_no_size_or_latency")
COLLECTOR_POLICY="aligned_5m_and_15m"


def safe_paths(c):
    root=Path(c["work_dir"])
    if root.is_symlink():raise ValueError("unsafe position research root")
    root.mkdir(parents=True,exist_ok=True)
    protected=[Path(str(c[k]["db"])+suffix) for k in ("recording","paper") if c.get(k)
               for suffix in ("","-wal","-shm","-journal")]
    for name in (REPORT,STATE,HISTORY,FORWARD_HISTORY,"position-research.writer-lock.sqlite"):
        p=root/name
        if p.is_symlink() or any(p.resolve()==x.resolve() or (p.exists() and x.exists() and p.samefile(x)) for x in protected):
            raise ValueError("unsafe position research output")
    return root


def check_baseline(result,raw,sample,cost):
    if result["status"]!=raw["status"]:
        raise ValueError("fixed replay differs from recorded baseline status")
    if result["status"] in ex.COMPLETE:
        if (not math.isclose(result["net_r"],sample["net_r"],rel_tol=1e-9,abs_tol=1e-8)
                or result["entry"]!=raw["entry"] or result["entry_ts"]!=raw["entry_ts"]
                or not math.isclose(result["risk"],abs(raw["entry"]-raw["candidate"]["stop_reference"]),rel_tol=1e-9,abs_tol=1e-8)
                or result["exit_ts"]!=raw["exit_ts"]):
            raise ValueError("fixed replay differs from recorded baseline outcome")


def matched_row(db,c,raw,sample,names,through):
    p=raw["candidate"];ts=raw["recorded_ts"]
    results=ex.replay(db,c["symbol"],raw["seq"],ts,p,ts+review.PURGE_SECONDS,
                      c["recording"]["cost_points"],c["recording"]["tick"],names,through_seq=through)
    check_baseline(results[BASELINE],raw,sample,c["recording"]["cost_points"])
    return dict(ts=ts,seq=raw["seq"],side=p["side"],model=p["model"],outcomes=results)


def raw_lookup(part):
    lookup={}
    for r in sorted((r for r in part["rows"] if r["source"]=="discovery"),
                    key=lambda r:(r["recorded_ts"],r["seq"],r["candidate"]["model"],r["candidate"]["side"])):
        lookup.setdefault((r["recorded_ts"],r["seq"]),r)
    return lookup


def historical_sample(db,c,part,names,through):
    common=aq.common_sample(part,c["recording"]["cost_points"])
    lookup=raw_lookup(part)
    return dict(total_candidates=common["total_candidates"],purged=common["purged"],skipped_overlap=common["skipped_overlap"],
                rows=[matched_row(db,c,lookup[(r["ts"],r["seq"])],r,names,through) for r in common["rows"]])


def validate_rows(s,lo,hi,names,*,pending=0):
    rows=s["rows"]
    if (not isinstance(rows,list) or len(rows)>review.MAX_DAYS*24
            or any(not count(s[k]) for k in ("total_candidates","purged","skipped_overlap"))
            or s["total_candidates"]!=len(rows)+s["purged"]+s["skipped_overlap"]+pending):
        raise ValueError("invalid paired sample counts")
    next_allowed=lo
    for r in rows:
        if (not finite(r["ts"]) or not next_allowed<=r["ts"] or r["ts"]+review.PURGE_SECONDS>=hi
                or not count(r["seq"]) or r["seq"]==0 or r["side"] not in ("BUY","SELL")
                or not isinstance(r["model"],str) or not r["model"] or set(r["outcomes"])!=set(names)):
            raise ValueError("invalid paired observation")
        next_allowed=r["ts"]+review.PURGE_SECONDS
        base=r["outcomes"][BASELINE]
        for k,a in r["outcomes"].items():
            if (a["status"] not in ex.COMPLETE|{"invalid_entry","censored"} or type(a["partial"])!=bool
                    or not count(a["ratchets"]) or any(a[field]!=base[field] for field in ("entry","entry_ts","risk"))
                    or (a["entry"] is not None and (not finite(a["entry"]) or a["entry"]<=0))
                    or (a["entry_ts"] is not None and (not finite(a["entry_ts"]) or not r["ts"]<a["entry_ts"]<=r["ts"]+review.PURGE_SECONDS))
                    or (a["risk"] is not None and (not finite(a["risk"]) or a["risk"]<=0))):
                raise ValueError("invalid matched entry or outcome")
            if a["status"] in ex.COMPLETE:
                if (not all(finite(a[x]) for x in ("entry","entry_ts","risk","exit_ts","net_r","giveback_r"))
                        or not a["entry_ts"]<=a["exit_ts"]<=r["ts"]+review.PURGE_SECONDS or a["giveback_r"]<0):
                    raise ValueError("invalid complete paired outcome")
            elif any(a[x] is not None for x in ("exit_ts","net_r","giveback_r")):
                raise ValueError("unresolved outcomes cannot have return")
            if k==BASELINE and (a["partial"] or a["ratchets"]):raise ValueError("fixed baseline managed")
    return s


def evaluate(s,name):
    rows=s["rows"];pairs=[r for r in rows if all(r["outcomes"][k]["status"] in ex.COMPLETE for k in (BASELINE,name))]
    base=[r["outcomes"][BASELINE]["net_r"] for r in pairs];managed=[r["outcomes"][name]["net_r"] for r in pairs]
    delta=[b-a for a,b in zip(base,managed)];stress=PLAN["extra_managed_stress_r"]
    days=defaultdict(list)
    for r,d in zip(pairs,delta):days[datetime.fromtimestamp(r["ts"],review.IST).date().isoformat()].append(d)
    dailies={k:dict(pairs=len(v),delta_r=math.fsum(v),stressed_delta_r=math.fsum(v)-stress*len(v)) for k,v in sorted(days.items())}
    ds=[d["delta_r"] for d in dailies.values()];stressed=[d["stressed_delta_r"] for d in dailies.values()]
    total=math.fsum(delta);total_stress=total-stress*len(pairs)
    early=[r for r in pairs if r["outcomes"][name]["exit_ts"]<r["outcomes"][BASELINE]["exit_ts"]]
    n=len(pairs);unresolved=aq.ratio(len(rows)-n,len(rows))
    out=dict(policy=name,total=len(rows),pairs=n,unresolved_fraction=unresolved,days=len(days),
        baseline_complete=sum(r["outcomes"][BASELINE]["status"] in ex.COMPLETE for r in rows),
        managed_complete=sum(r["outcomes"][name]["status"] in ex.COMPLETE for r in rows),
        baseline_mean_r=mean(base) if n else None,managed_mean_r=mean(managed) if n else None,
        managed_stressed_mean_r=mean(managed)-stress if n else None,
        paired_delta_r=mean(delta) if n else None,stressed_delta_r=mean(delta)-stress if n else None,
        baseline_drawdown_r=aq.drawdown(base),managed_drawdown_r=aq.drawdown(managed),
        baseline_mean_giveback_r=mean(r["outcomes"][BASELINE]["giveback_r"] for r in pairs) if n else None,
        managed_mean_giveback_r=mean(r["outcomes"][name]["giveback_r"] for r in pairs) if n else None,
        partial_count=sum(r["outcomes"][name]["partial"] for r in pairs),
        early_exit_underperformed=sum(r["outcomes"][name]["net_r"]<r["outcomes"][BASELINE]["net_r"] for r in early),
        early_exit_outperformed=sum(r["outcomes"][name]["net_r"]>r["outcomes"][BASELINE]["net_r"] for r in early),
        baseline_outcomes=dict(Counter(r["outcomes"][BASELINE]["status"] for r in rows)),
        managed_outcomes=dict(Counter(r["outcomes"][name]["status"] for r in rows)),
        daily=dailies)
    out["gates"]=dict(paired_sample=n>=PLAN["min_pairs"],paired_days=len(days)>=PLAN["min_days"],
        paired_unresolved=unresolved is not None and unresolved<=PLAN["max_unresolved"],
        positive_stressed_expectancy=out["managed_stressed_mean_r"] is not None and out["managed_stressed_mean_r"]>0,
        paired_improvement=out["paired_delta_r"] is not None and out["paired_delta_r"]>=PLAN["min_delta_r"],
        stressed_improvement=out["stressed_delta_r"] is not None and out["stressed_delta_r"]>=PLAN["min_delta_r"],
        drawdown_not_worse=out["managed_drawdown_r"]<=out["baseline_drawdown_r"]+1e-10,
        daily_stability=bool(ds) and sum(d>0 for d in ds)/len(ds)>=PLAN["min_positive_day_fraction"],
        leave_one_day_out=len(ds)>=2 and all(total-d>1e-10 for d in ds) and all(total_stress-d>1e-10 for d in stressed))
    out["passes"]=all(out["gates"].values())
    return out


def select(dev):
    comparisons={name:evaluate(dev,name) for name in NAMES if name!=BASELINE}
    eligible=[name for name,m in comparisons.items() if m["passes"]]
    choice=min(eligible,key=lambda x:(-comparisons[x]["stressed_delta_r"],x)) if eligible else None
    return choice,comparisons


def derive(dev,hold):
    choice,comparisons=select(dev)
    if not choice:
        if hold is not None:raise ValueError("position holdout must stay unevaluated")
        status="no_development_proposal";result=None
    else:
        if hold is None:raise ValueError("missing selected position holdout")
        result=evaluate(hold,choice);status=PASS if result["passes"] else "holdout_rejected"
    return dict(status=status,selected_policy=choice,development=comparisons,holdout=result)


def validate_q(q,symbol):
    validate_flags(q,symbol,MODE)
    if (q["plan"]!=PLAN or not shadow.hex_digest(q["source_sha256"]) or not shadow.hex_digest(q["source_fingerprint"])
            or not count(q["source_end_seq"]) or q["source_end_seq"]==0 or not isinstance(q["source_path"],str)
            or not finite(q["tick"]) or q["tick"]<=0 or not finite(q["cost_points"]) or q["cost_points"]<0
            or q["retrospective_holdout"] is not True or q["other_experiment_holdout_use_unverified"] is not True):
        raise ValueError("invalid position qualification")
    lo,mid,hi=map(review.midnight,(q["start_date"],q["cutoff_date"],q["end_date_exclusive"]))
    if not lo<mid<hi or hi-lo>review.MAX_DAYS*86400:raise ValueError("invalid position dates")
    dev,hold=q["evidence"]["development"],q["evidence"]["holdout"]
    validate_rows(dev,lo,mid,NAMES)
    choice,_=select(dev)
    if hold is not None:validate_rows(hold,mid,hi,(BASELINE,choice))
    if any(q[k]!=v for k,v in derive(dev,hold).items()):raise ValueError("position aggregates changed")
    return q


def publish(c,source):
    root=safe_paths(c);symbol=c["symbol"];cfg=shadow.settings(c)
    review.validate_review(source,symbol)
    if source["tick"]!=cfg["tick"] or source["cost_points"]!=cfg["cost_points"]:
        raise ValueError("position research source settings differ")
    with writer_lease(root/"position-research"):
        history=root/HISTORY;history.mkdir(exist_ok=True);dest=root/REPORT
        sha=aq.digest(source);archive=history/(sha+".json")
        if dest.exists():validate_q(read_object(dest,max_bytes=MAX_BYTES),symbol)
        if archive.exists() or archive.is_symlink():
            q=validate_q(read_object(archive,max_bytes=MAX_BYTES),symbol)
            if q["source_sha256"]!=sha or q["source_path"]!=cfg["source"]:raise ValueError("position archive conflict")
            if not dest.exists():write_json(dest,q)
            return q
        with closing(shadow.source_connection(c)) as db:
            db.execute("BEGIN")
            through=source["source_end_seq"];fp=shadow.fingerprint(db,symbol,through)
            dev=historical_sample(db,c,source["partitions"]["development"],NAMES,through)
            choice,_=select(dev)
            hold=None
            if choice:
                cut,end=map(review.midnight,(source["cutoff_date"],source["end_date_exclusive"]))
                for p in history.glob("*.json"):
                    prior=validate_q(read_object(p,max_bytes=MAX_BYTES),symbol)
                    if prior["holdout"] is not None and max(cut,review.midnight(prior["cutoff_date"]))<min(end,review.midnight(prior["end_date_exclusive"])):
                        raise ValueError("position holdout already reserved")
                hold=historical_sample(db,c,source["partitions"]["holdout"],(BASELINE,choice),through)
        q=validate_q(dict(schema_version=1,mode=MODE,symbol=symbol,plan=PLAN,source_sha256=sha,source_end_seq=through,
            source_path=cfg["source"],source_fingerprint=fp,tick=cfg["tick"],cost_points=cfg["cost_points"],
            start_date=source["start_date"],cutoff_date=source["cutoff_date"],end_date_exclusive=source["end_date_exclusive"],
            retrospective_holdout=True,other_experiment_holdout_use_unverified=True,evidence=dict(development=dev,holdout=hold),
            **derive(dev,hold),**flags()),symbol)
        write_json(archive,q);write_json(dest,q)
        return q


def q_projection(q):
    return {k:v for k,v in q.items() if k not in ("evidence","source_path","source_fingerprint")}


def contract(c,q,now,head,fp):
    return dict(**shadow.settings(c),qualification_sha256=aq.digest(q),qualification_source_sha256=q["source_sha256"],
        qualification_source_end_seq=q["source_end_seq"],qualification_end_date=q["end_date_exclusive"],policy=COLLECTOR_POLICY,
        discovery_version=shadow.VERSION,plan=dict(aq.PLAN),start=now,end=now+shadow.DURATION,start_seq=head,
        start_fingerprint=fp,min_scan_fraction=shadow.MIN_SCAN_FRACTION,position_collector=FORWARD_MODE)


def paired_sample(s):
    w=s["collector"]
    return dict(total_candidates=w["total_candidates"],purged=w["purged"],skipped_overlap=w["skipped_overlap"],rows=s["matched"])


def validate_forward(s,symbol):
    validate_flags(s,symbol,FORWARD_MODE);q=validate_q(s["qualification"],symbol)
    w=shadow.validate_state(s["collector"],symbol);c=w["contract"]
    if (q["status"]!=PASS or s["selected_policy"]!=q["selected_policy"] or s["campaign_id"]!=w["campaign_id"]
            or c.get("position_collector")!=FORWARD_MODE or c["policy"]!=COLLECTOR_POLICY or c["qualification_sha256"]!=aq.digest(q)
            or c["qualification_source_sha256"]!=q["source_sha256"] or c["qualification_source_end_seq"]!=q["source_end_seq"]
            or c["qualification_end_date"]!=q["end_date_exclusive"] or c["source"]!=q["source_path"]
            or c["tick"]!=q["tick"] or c["cost_points"]!=q["cost_points"] or c["start"]>review.midnight(q["end_date_exclusive"])+MAX_AGE):
        raise ValueError("position campaign contract changed")
    matured=[r for r in w["rows"] if r["status"]!="pending"]
    common={r["seq"]:r for r in shadow.sample_from_state(w)["rows"]}
    validate_rows(paired_sample(s),c["start"],c["end"],(BASELINE,s["selected_policy"]),pending=len(w["rows"])-len(matured))
    if len(s["matched"])!=len(matured):raise ValueError("position matched evidence incomplete")
    for row,raw in zip(s["matched"],matured):
        if (row["seq"]!=raw["seq"] or row["ts"]!=raw["recorded_ts"] or row["side"]!=raw["candidate"]["side"]
                or row["model"]!=raw["candidate"]["model"]):raise ValueError("position schedule changed")
        check_baseline(row["outcomes"][BASELINE],raw,common[row["seq"]],c["cost_points"])
    return s


def forward_projection(s):
    w=s["collector"];c=w["contract"];m=evaluate(paired_sample(s),s["selected_policy"])
    coverage=min(1,w["eligible_scan_count"]/(shadow.DURATION//60))
    passed=w["finalized"] and coverage>=shadow.MIN_SCAN_FRACTION and m["passes"]
    return dict(schema_version=1,mode=FORWARD_MODE,symbol=s["symbol"],campaign_id=s["campaign_id"],selected_policy=s["selected_policy"],
        status=FORWARD_PASS if passed else "completed_rejected" if w["finalized"] else "collecting",finalized=w["finalized"],
        start=c["start"],end=c["end"],checked_at=w["checked_at"],start_seq=c["start_seq"],cursor=w["cursor"],metrics=m,
        pending=sum(r["status"]=="pending" for r in w["rows"]),scan_fraction=coverage,scan_coverage_gate=coverage>=shadow.MIN_SCAN_FRACTION,**flags())


def start(c,*,now=None):
    root=safe_paths(c);symbol=c["symbol"]
    with writer_lease(root/"position-research"):
        path=root/STATE;old=validate_forward(read_object(path,max_bytes=MAX_BYTES),symbol) if path.exists() else None
        if old and not old["collector"]["finalized"]:
            shadow.ensure_settings(old["collector"],c);return forward_projection(old)
        q=validate_q(read_object(root/REPORT,max_bytes=MAX_BYTES),symbol)
        if q["status"]!=PASS:raise ValueError("no passing position qualification")
        if old and aq.digest(q)==aq.digest(old["qualification"]):
            shadow.ensure_settings(old["collector"],c);return forward_projection(old)
        history=root/FORWARD_HISTORY;history.mkdir(exist_ok=True)
        for p in history.glob("*.json"):
            if aq.digest(validate_forward(read_object(p,max_bytes=MAX_BYTES),symbol)["qualification"])==aq.digest(q):
                raise ValueError("position qualification already used")
        with closing(shadow.source_connection(c)) as db:
            db.execute("BEGIN");head,head_ts=shadow.head_at(db,symbol);now=shadow.source_now(now,head_ts);cfg=shadow.settings(c)
            end=review.midnight(q["end_date_exclusive"])
            if (not end<=now<=end+MAX_AGE or (old and now<old["collector"]["checked_at"])
                    or cfg["source"]!=q["source_path"] or cfg["tick"]!=q["tick"] or cfg["cost_points"]!=q["cost_points"]
                    or head<q["source_end_seq"] or shadow.fingerprint(db,symbol,q["source_end_seq"])!=q["source_fingerprint"]
                    or not quote_health(db,symbol,now)):raise ValueError("position evidence/source stale or incompatible")
            k=contract(c,q,now,head,shadow.fingerprint(db,symbol,head))
        s=validate_forward(dict(schema_version=1,mode=FORWARD_MODE,symbol=symbol,qualification=q,collector=shadow.new_state(k),
            matched=[],campaign_id=aq.digest(k),selected_policy=q["selected_policy"],**flags()),symbol)
        if old:
            archive=history/(old["campaign_id"]+".json")
            if archive.exists() and read_object(archive,max_bytes=MAX_BYTES)!=old:raise ValueError("position archive conflict")
            if not archive.exists():write_json(archive,old)
        write_json(path,s);return forward_projection(s)


def update(c,*,now=None):
    root=safe_paths(c)
    with writer_lease(root/"position-research"):
        path=root/STATE;s=validate_forward(read_object(path,max_bytes=MAX_BYTES),c["symbol"]);w=s["collector"]
        shadow.ensure_settings(w,c)
        if not w["finalized"]:
            with closing(shadow.source_connection(c)) as db:
                db.execute("BEGIN");shadow.advance_in_connection(db,c,w,now=now)
                existing={r["seq"] for r in s["matched"]}
                common={r["seq"]:r for r in shadow.sample_from_state(w)["rows"]}
                for raw in w["rows"]:
                    if raw["status"]!="pending" and raw["seq"] not in existing:
                        s["matched"].append(matched_row(db,c,raw,common[raw["seq"]],(BASELINE,s["selected_policy"]),w["cursor"]))
            validate_forward(s,c["symbol"]);write_json(path,s)
        return forward_projection(s)


def read_report(directory,symbol):
    result=dict(status="not_configured" if directory is None else "missing",qualification=None,forward=None,**flags())
    if directory is None:return result
    root=Path(directory)
    for name,key,validator,projector in ((REPORT,"qualification",validate_q,q_projection),(STATE,"forward",validate_forward,forward_projection)):
        p=root/name
        if not p.exists() and not p.is_symlink():continue
        try:result[key]=projector(validator(read_object(p,max_bytes=MAX_BYTES),symbol))
        except ERRORS:result[key]=dict(status="unavailable",**flags())
    result["status"]="available" if any(result[k] and result[k]["status"]!="unavailable" for k in ("qualification","forward")) else "unavailable" if any(result[k] for k in ("qualification","forward")) else "missing"
    return result


def daily(c,*,now=None):
    now=time.time() if now is None else now;root=Path(c["work_dir"]);path=root/review.REPORT_FILE
    if not path.exists():return dict(status="waiting_for_opportunity_review")
    current=read_report(root,c["symbol"])
    if (current["forward"] or {}).get("status") in ("collecting","unavailable"):return dict(status="position_forward_in_progress_or_unavailable")
    src=read_object(path,max_bytes=64*1024*1024)
    if not 0<=now-review.midnight(src["end_date_exclusive"])<=MAX_AGE:return dict(status="position_review_stale")
    q=publish(c,src)
    return dict(status=q["status"],selected_policy=q["selected_policy"])


def main():
    from automation_config import load
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--config",required=True)
    g=p.add_mutually_exclusive_group(required=True)
    for option in ("qualify","start","update","watch","status"):g.add_argument("--"+option,action="store_true")
    a=p.parse_args()
    try:
        while True:
            c=load(a.config)
            if a.qualify:r=q_projection(publish(c,read_object(c["work_dir"]/review.REPORT_FILE,max_bytes=64*1024*1024)))
            elif a.start:r=start(c)
            elif a.status:r=read_report(c["work_dir"],c["symbol"])
            else:r=update(c)
            print(json.dumps(r,allow_nan=False),flush=True)
            if not a.watch or r["finalized"]:return
            time.sleep(60)
    except KeyboardInterrupt:return
    except ERRORS as exc:p.error(str(exc))


if __name__=="__main__":main()
