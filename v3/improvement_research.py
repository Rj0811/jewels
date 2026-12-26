"""Causal adverse-condition hypotheses and two frozen prospective validation folds.

No trading authority. No reconstruction of unavailable signals or learned model
parameters; a bounded, predeclared catalog is selected on development only.
"""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import date,datetime,timedelta
import json
import math
from pathlib import Path
from statistics import mean
import time

import adaptive_qualification as aq
import adaptive_shadow as sh
import market_context as mc
import opportunity_review as op
from context_research import flags,validate_flags,ERRORS,sample as context_sample
from journal import writer_lease
from production_status import finite,count,read_object
from research_runner import write_json
from signal_analytics import _quote
from structure_analytics import outcome,COMPLETE

MODE="adverse_condition_improvement_v1";FORWARD_MODE="adverse_condition_forward_v1"
REPORT="improvement-proposal.json";STATE="improvement-forward.json"
HISTORY="improvement-proposal-history";FORWARD_HISTORY="improvement-forward-history"
MAX_BYTES=16*1024*1024;MAX_AGE=7*86400;WEEK=7*86400
ANCHOR=date(1970,1,5)
PASS="eligible_for_frozen_forward";FORWARD_PASS="two_fold_research_validated"
# Fixed, mutually testable single-condition exclusions. No threshold search.
CATALOG={
    "avoid_opposed_higher_bias":("higher_bias","opposed",None),
    "avoid_mixed_higher_bias":("higher_bias","mixed",None),
    "avoid_choppy_regime":("regime","choppy",None),
    "avoid_transition_regime":("regime","transition",None),
    "avoid_expanding_volatility":("volatility","expansion",None),
    "avoid_compressed_volatility":("volatility","compression",None),
    "avoid_opposed_depth":("side_depth","opposed",None),
    "avoid_wide_spread":("spread","wide",None),
    "continuation_avoid_opposed_higher_bias":("higher_bias","opposed","structure_continuation"),
    "raid_reversal_avoid_opposed_depth":("side_depth","opposed","liquidity_raid_reversal"),
    "zone_flip_avoid_wide_spread":("spread","wide","zone_flip_retest"),
}
PLAN=dict(base_gates=dict(aq.PLAN),catalog={k:list(v) for k,v in CATALOG.items()},development_days=14,
    forward_days=14,fold_days=7,min_excluded_complete=12,min_excluded_days=3,
    min_known_fraction=.90,min_versioned_fraction=.90,min_negative_day_fraction=2/3,
    min_scan_fraction=sh.MIN_SCAN_FRACTION,unknown_action="retain_baseline",retrospective_development=True,
    prospective_selection_frozen=True)
CARRIER="aligned_5m_and_15m"


def window(now):
    today=datetime.fromtimestamp(now,op.IST).date()
    end=ANCHOR+timedelta(days=((today-ANCHOR).days//14)*14)
    return (end-timedelta(days=14)).isoformat(),end.isoformat()


def safe_paths(c):
    root=Path(c["work_dir"])
    if root.is_symlink():raise ValueError("unsafe improvement root")
    root.mkdir(parents=True,exist_ok=True)
    protected=[Path(str(c[k]["db"])+x) for k in ("recording","paper") if c.get(k) for x in ("","-wal","-shm","-journal")]
    for name in (REPORT,STATE,HISTORY,FORWARD_HISTORY,"improvement-research.writer-lock.sqlite"):
        p=root/name
        if p.is_symlink() or any(p.resolve()==j.resolve() or (p.exists() and j.exists() and p.samefile(j)) for j in protected):
            raise ValueError("unsafe improvement output")
    return root


def condition(r,policy):
    dimension,value,model=CATALOG[policy];ctx=r["context"]
    if model is not None and r["model"]!=model:return False
    if ctx is None:return None
    if dimension=="side_depth":
        liquidity=ctx["liquidity"]
        observed="unknown" if liquidity=="unknown" else "opposed" if liquidity==("ask_heavy" if r["side"]=="BUY" else "bid_heavy") else "other"
    else:observed=mc.groups(r,ctx)[dimension]
    return None if observed=="unknown" else observed==value


def compare(rows,policy):
    decisions=[condition(r,policy) for r in rows]
    # Unknown conditions stay in the baseline, never treated as avoided losers.
    model=CATALOG[policy][2]
    applicable=[d for r,d in zip(rows,decisions) if model is None or r["model"]==model]
    enriched=[dict(r,features={policy:d is not True}) for r,d in zip(rows,decisions)]
    m=aq.evaluate(dict(rows=enriched),policy)
    excluded=[r for r,d in zip(rows,decisions) if d is True]
    complete=[r for r in excluded if r["status"] in COMPLETE]
    daily=defaultdict(list)
    for r in complete:daily[datetime.fromtimestamp(r["ts"],op.IST).date().isoformat()].append(r["net_r"])
    vals=[r["net_r"] for r in complete]
    day_values=[math.fsum(v) for v in daily.values()]
    m.update(excluded_count=len(excluded),excluded_complete=len(complete),excluded_days=len(daily),
        excluded_mean_r=mean(vals) if vals else None,excluded_positive=sum(v>0 for v in vals),
        excluded_negative=sum(v<0 for v in vals),excluded_unresolved_fraction=aq.ratio(len(excluded)-len(complete),len(excluded)),
        excluded_negative_day_fraction=aq.ratio(sum(v<0 for v in day_values),len(day_values)),
        applicable_count=len(applicable),unknown_applicable_count=sum(d is None for d in applicable),
        known_fraction=aq.ratio(sum(d is not None for d in applicable),len(applicable)),
        versioned_fraction=aq.ratio(sum(r["context"] is not None for r in rows),len(rows)))
    m["gates"].update(excluded_sample=len(complete)>=PLAN["min_excluded_complete"],
        excluded_days=len(daily)>=PLAN["min_excluded_days"],
        excluded_negative_expectancy=m["excluded_mean_r"] is not None and m["excluded_mean_r"]<0,
        excluded_negative_day_stability=m["excluded_negative_day_fraction"] is not None and m["excluded_negative_day_fraction"]>=PLAN["min_negative_day_fraction"],
        excluded_unresolved=m["excluded_unresolved_fraction"] is not None and m["excluded_unresolved_fraction"]<=aq.PLAN["max_unresolved"],
        known_context=m["known_fraction"] is not None and m["known_fraction"]>=PLAN["min_known_fraction"],
        versioned_context=m["versioned_fraction"] is not None and m["versioned_fraction"]>=PLAN["min_versioned_fraction"])
    m["passes"]=all(m["gates"].values())
    return m


def sample(w):
    c=w["contract"]
    ss=context_sample(dict(start=c["start"],end=c["end"],rows=w["rows"]),c["cost_points"])
    return ss["rows"]


def coverage(w):
    return [min(1,n/(WEEK//60)) for n in w["fold_scans"]]


def validated_collector(w,symbol,role):
    sh.validate_state(w,symbol);c=w["contract"];v=w["fold_scans"]
    if (c.get("improvement_role")!=role or c["policy"]!=CARRIER or not isinstance(v,list) or len(v)!=2
        or any(not count(n) or n>WEEK//60+1 for n in v) or sum(v)!=w["eligible_scan_count"]):
        raise ValueError("invalid improvement collector")
    sample(w)
    return w


def derive(w):
    rows=sample(w);comparisons={p:compare(rows,p) for p in CATALOG}
    covered=all(v>=PLAN["min_scan_fraction"] for v in coverage(w))
    eligible=[p for p,v in comparisons.items() if v["passes"]] if covered else []
    selected=min(eligible,key=lambda p:(-comparisons[p]["paired_stressed_delta_r"],p)) if eligible else None
    return dict(status=PASS if selected else "no_development_proposal" if covered else "insufficient_development_coverage",
        selected_policy=selected,comparisons=comparisons,scan_fractions=coverage(w),sample_count=len(rows))


def prefix(db,symbol,ts):
    v=db.execute("SELECT seq,observed_ts FROM events WHERE symbol=? AND observed_ts<=? ORDER BY seq DESC LIMIT 1",(symbol,ts)).fetchone()
    return v if v else (0,None)


def collector_contract(c,role,start,head,fp,source_seq,source_digest,end_date):
    # Private carrier only; its existing policy is not evaluated or activated.
    return dict(**sh.settings(c),qualification_sha256=source_digest,qualification_source_sha256=source_digest,
        qualification_source_end_seq=source_seq,qualification_end_date=end_date,policy=CARRIER,
        discovery_version=sh.VERSION,plan=dict(aq.PLAN),start=start,end=start+sh.DURATION,
        start_seq=head,start_fingerprint=fp,min_scan_fraction=sh.MIN_SCAN_FRACTION,improvement_role=role)


def new_collector(contract):
    w=sh.new_state(contract);w["fold_scans"]=[0,0];return w


def advance(db,c,w,now):
    contract=w["contract"];role=contract["improvement_role"];symbol=c["symbol"]
    validated_collector(w,symbol,role);sh.ensure_settings(w,c)
    if w["finalized"]:raise ValueError("collector finalized")
    head,head_ts=prefix(db,symbol,now);sh.source_now(now,head_ts)
    if now<w["checked_at"] or head<w["cursor"]:raise ValueError("improvement source or clock regressed")
    for seq,fp in ((contract["start_seq"],contract["start_fingerprint"]),(w["cursor"],w["cursor_fingerprint"])):
        if sh.fingerprint(db,symbol,seq)!=fp:raise ValueError("improvement source checkpoint changed")
    for seq,k,ets,ts,raw in db.execute("SELECT seq,kind,exchange_ts,observed_ts,payload FROM events WHERE symbol=? AND seq>? AND seq<=? AND kind IN ('structure_candidate','structure_scan','feed_reset') ORDER BY seq",(symbol,w["cursor"],head)):
        before=w["eligible_scan_count"]
        payload=json.loads(raw);sh.ingest_event(w,seq,k,ets,ts,payload,now)
        if w["eligible_scan_count"]>before:
            fold=int(ts>=contract["start"]+WEEK);w["fold_scans"][fold]+=1
    w["cursor"]=head;w["cursor_fingerprint"]=sh.fingerprint(db,symbol,head)
    for row in w["rows"]:
        deadline=row["recorded_ts"]+op.PURGE_SECONDS
        if row["status"]=="pending" and now>=deadline:
            value=outcome(db,symbol,row["seq"],row["recorded_ts"],row["candidate"],deadline,contract["cost_points"],through_seq=head)
            if value["status"]=="pending":raise ValueError("mature outcome pending")
            row.update(value)
    w.update(checked_at=now,finalized=now>=contract["end"])
    return validated_collector(w,symbol,role)


def validate_proposal(q,symbol):
    validate_flags(q,symbol,MODE);w=validated_collector(q["collector"],symbol,"development");c=w["contract"]
    lo,hi=map(op.midnight,(q["start_date"],q["end_date_exclusive"]))
    if (q["plan"]!=PLAN or not w["finalized"] or c["start"]!=lo or c["end"]!=hi or w["checked_at"]!=hi
        or q["start_date"]!=window(hi)[0] or q["end_date_exclusive"]!=window(hi)[1] or c["qualification_end_date"]!=q["start_date"]
        or not finite(q["checked_at"]) or q["checked_at"]<hi or c["qualification_source_end_seq"]!=c["start_seq"]
        or c["qualification_sha256"]!=aq.digest(dict(plan=PLAN,start_date=q["start_date"],end_date=q["end_date_exclusive"]))
        or c["qualification_source_sha256"]!=c["qualification_sha256"]):
        raise ValueError("invalid improvement proposal")
    # Selection is always recomputed on development only.
    if any(q[k]!=v for k,v in derive(w).items()):raise ValueError("improvement proposal metrics changed")
    return q


def proposal_projection(q):
    return {k:v for k,v in q.items() if k!="collector"}


def validate_forward(s,symbol):
    validate_flags(s,symbol,FORWARD_MODE)
    q=validate_proposal(s["proposal"],symbol);w=validated_collector(s["collector"],symbol,"forward")
    c=w["contract"];p=q["collector"];pc=p["contract"]
    if (q["status"]!=PASS or s["selected_policy"]!=q["selected_policy"] or s["campaign_id"]!=w["campaign_id"]
        or c["qualification_sha256"]!=aq.digest(q) or c["qualification_source_sha256"]!=aq.digest(q)
        or c["qualification_source_end_seq"]!=p["cursor"] or c["qualification_end_date"]!=q["end_date_exclusive"]
        or any(c[k]!=pc[k] for k in ("source","tick","cost_points"))
        or not q["checked_at"]<=c["start"]<=pc["end"]+MAX_AGE):
        raise ValueError("frozen improvement campaign changed")
    return s


def forward_projection(s):
    w=s["collector"];c=w["contract"];policy=s["selected_policy"];rows=sample(w);mid=c["start"]+WEEK
    # Reserve the common baseline schedule first, then purge a horizon crossing
    # the fold boundary. No skipped row is replaced with a later opportunity.
    fold_rows=[[r for r in rows if c["start"]<=r["ts"] and r["ts"]+op.PURGE_SECONDS<mid],
               [r for r in rows if mid<=r["ts"]]]
    fractions=coverage(w);folds=[]
    for i,rr in enumerate(fold_rows):
        m=compare(rr,policy);passed=m["passes"] and fractions[i]>=PLAN["min_scan_fraction"]
        folds.append(dict(start=c["start"]+i*WEEK,end=c["start"]+(i+1)*WEEK,metrics=m,
            scan_fraction=fractions[i],scan_coverage_gate=fractions[i]>=PLAN["min_scan_fraction"],passes=passed))
    passed=w["finalized"] and all(f["passes"] for f in folds)
    return dict(status=FORWARD_PASS if passed else "completed_rejected" if w["finalized"] else "collecting",
        campaign_id=s["campaign_id"],selected_policy=policy,start=c["start"],end=c["end"],checked_at=w["checked_at"],
        finalized=w["finalized"],folds=folds,midpoint_purged=len(rows)-sum(map(len,fold_rows)),pending=sum(r["status"]=="pending" for r in rows),
        cursor=w["cursor"],**flags())


def path_read(path,validator,symbol):
    return validator(read_object(path,max_bytes=MAX_BYTES),symbol)


def save(path,r):
    if len(json.dumps(r,indent=2,allow_nan=False).encode())+1>MAX_BYTES:raise ValueError("improvement artifact too large")
    write_json(path,r)


def propose(c,*,now=None):
    now=time.time() if now is None else now
    if not finite(now) or now<=0:raise ValueError("invalid improvement clock")
    root=safe_paths(c);symbol=c["symbol"];start_date,end_date=window(now);lo,hi=map(op.midnight,(start_date,end_date))
    with writer_lease(root/"improvement-research"):
        history=root/HISTORY;history.mkdir(exist_ok=True);dest=root/REPORT;archive=history/(start_date+".json")
        old=path_read(dest,validate_proposal,symbol) if dest.exists() else None
        forward=path_read(root/STATE,validate_forward,symbol) if (root/STATE).exists() else None
        if forward and (not forward["collector"]["finalized"] or lo<forward["collector"]["contract"]["end"]):
            return dict(status="waiting_for_disjoint_development",**flags())
        if old and old["checked_at"]>now:raise ValueError("improvement clock regressed")
        # A new development source cannot reuse an earlier forward window,
        # including campaigns moved into the archive.
        for p in (root/FORWARD_HISTORY).glob("*.json"):
            prior=path_read(p,validate_forward,symbol)["collector"]["contract"]
            if max(lo,prior["start"])<min(hi,prior["end"]):
                return dict(status="waiting_for_disjoint_development",**flags())
        if archive.exists() or archive.is_symlink():
            q=path_read(archive,validate_proposal,symbol);sh.ensure_settings(q["collector"],c)
            if not dest.exists() or old!=q:save(dest,q)
            return proposal_projection(q)
        with closing(sh.source_connection(c)) as db:
            db.execute("BEGIN")
            # Require observed data on both sides of the fixed window; scan
            # coverage provides an independent minimum, not completeness proof.
            start=db.execute("SELECT seq,observed_ts FROM events WHERE symbol=? AND observed_ts<? ORDER BY seq DESC LIMIT 1",(symbol,lo)).fetchone()
            tail,_=prefix(db,symbol,now)
            end_seen=db.execute("SELECT 1 FROM events WHERE symbol=? AND observed_ts>=? AND seq<=? LIMIT 1",(symbol,hi,tail)).fetchone()
            if start is None or end_seen is None:return dict(status="waiting_for_full_development_span",start_date=start_date,end_date_exclusive=end_date,**flags())
            seq=start[0];fingerprint=sh.fingerprint(db,symbol,seq)
            identity=aq.digest(dict(plan=PLAN,start_date=start_date,end_date=end_date))
            w=new_collector(collector_contract(c,"development",lo,seq,fingerprint,seq,identity,start_date))
            advance(db,c,w,hi)
        q=validate_proposal(dict(schema_version=1,mode=MODE,symbol=symbol,checked_at=now,plan=PLAN,
            start_date=start_date,end_date_exclusive=end_date,collector=w,**derive(w),**flags()),symbol)
        save(archive,q);save(dest,q);return proposal_projection(q)


def fresh_quote(db,symbol,head,now):
    r=db.execute("SELECT kind,exchange_ts,observed_ts,payload FROM events WHERE symbol=? AND seq<=? AND kind IN ('book','quote','feed_reset') ORDER BY seq DESC LIMIT 1",(symbol,head)).fetchone()
    return bool(r and r[0]!="feed_reset" and 0<=now-r[2]<=5 and 0<=r[2]-r[1]<=5 and _quote(r[0],r[2],json.loads(r[3]))["bid"])


def start(c,*,now=None):
    now=time.time() if now is None else now
    root=safe_paths(c);symbol=c["symbol"]
    with writer_lease(root/"improvement-research"):
        path=root/STATE;old=path_read(path,validate_forward,symbol) if path.exists() else None
        if old and not old["collector"]["finalized"]:
            sh.ensure_settings(old["collector"],c);return forward_projection(old)
        q=path_read(root/REPORT,validate_proposal,symbol);p=q["collector"];pc=p["contract"]
        if q["status"]!=PASS:raise ValueError("no eligible development hypothesis")
        if old and aq.digest(old["proposal"])==aq.digest(q):
            sh.ensure_settings(old["collector"],c);return forward_projection(old)
        history=root/FORWARD_HISTORY;history.mkdir(exist_ok=True)
        for path2 in history.glob("*.json"):
            prior=path_read(path2,validate_forward,symbol)
            if aq.digest(prior["proposal"])==aq.digest(q):raise ValueError("proposal already used")
        sh.ensure_settings(p,c)
        with closing(sh.source_connection(c)) as db:
            db.execute("BEGIN");head,ts=prefix(db,symbol,now);sh.source_now(now,ts)
            if (not q["checked_at"]<=now<=pc["end"]+MAX_AGE or head<p["cursor"] or
                (old and pc["start"]<old["collector"]["contract"]["end"]) or not fresh_quote(db,symbol,head,now)
                or any(sh.fingerprint(db,symbol,seq)!=fp for seq,fp in ((pc["start_seq"],pc["start_fingerprint"]),(p["cursor"],p["cursor_fingerprint"])))):
                raise ValueError("improvement proposal/source stale or incompatible")
            w=new_collector(collector_contract(c,"forward",now,head,sh.fingerprint(db,symbol,head),p["cursor"],aq.digest(q),q["end_date_exclusive"]))
        s=validate_forward(dict(schema_version=1,mode=FORWARD_MODE,symbol=symbol,proposal=q,collector=w,
            campaign_id=w["campaign_id"],selected_policy=q["selected_policy"],**flags()),symbol)
        if old:
            archive=history/(old["campaign_id"]+".json")
            if archive.exists() and read_object(archive,max_bytes=MAX_BYTES)!=old:raise ValueError("improvement archive conflict")
            if not archive.exists():save(archive,old)
        save(path,s);return forward_projection(s)


def update(c,*,now=None):
    now=time.time() if now is None else now
    root=safe_paths(c);symbol=c["symbol"]
    with writer_lease(root/"improvement-research"):
        path=root/STATE;s=path_read(path,validate_forward,symbol);w=s["collector"];sh.ensure_settings(w,c)
        if not w["finalized"]:
            with closing(sh.source_connection(c)) as db:
                db.execute("BEGIN");p=s["proposal"]["collector"];pc=p["contract"]
                if any(sh.fingerprint(db,symbol,seq)!=fp for seq,fp in ((pc["start_seq"],pc["start_fingerprint"]),(p["cursor"],p["cursor_fingerprint"]))):
                    raise ValueError("development source checkpoint changed")
                advance(db,c,w,now)
            validate_forward(s,symbol);save(path,s)
        return forward_projection(s)


def read_report(directory,symbol):
    out=dict(status="not_configured" if directory is None else "missing",proposal=None,forward=None,**flags())
    if directory is None:return out
    for name,key,validator,project in ((REPORT,"proposal",validate_proposal,proposal_projection),(STATE,"forward",validate_forward,forward_projection)):
        p=Path(directory)/name
        if not p.exists() and not p.is_symlink():continue
        try:out[key]=project(path_read(p,validator,symbol))
        except ERRORS:out[key]=dict(status="unavailable",**flags())
    out["status"]="available" if any(out[k] and out[k]["status"]!="unavailable" for k in ("proposal","forward")) else "unavailable" if any(out[k] for k in ("proposal","forward")) else "missing"
    return out


def main():
    from automation_config import load
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--config",required=True)
    g=p.add_mutually_exclusive_group(required=True)
    for cmd in ("propose","start","update","watch","status"):g.add_argument("--"+cmd,action="store_true")
    a=p.parse_args()
    try:
        while True:
            c=load(a.config)
            if a.propose:r=propose(c)
            elif a.start:r=start(c)
            elif a.status:r=read_report(c["work_dir"],c["symbol"])
            else:r=update(c)
            print(json.dumps(r,allow_nan=False),flush=True)
            if not a.watch or r["finalized"]:return
            time.sleep(60)
    except KeyboardInterrupt:return
    except ERRORS as exc:p.error(str(exc))


if __name__=="__main__":main()
