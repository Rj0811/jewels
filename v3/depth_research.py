"""Depth-aware replay of a completed position campaign and independent forward test."""
import argparse
from collections import Counter,defaultdict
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
import position_research as pr
import depth_exit_replay as ex
from context_research import flags,validate_flags,ERRORS
from journal import writer_lease
from production_status import finite,count,read_object
from research_runner import write_json
from clock import market_time

MODE="position_depth_review_v1";FORWARD_MODE="position_depth_forward_v1"
REPORT="depth-research.json";STATE="depth-forward.json"
HISTORY="depth-review-history";FORWARD_HISTORY="depth-forward-history"
MAX_BYTES=32*1024*1024;MAX_AGE=7*86400
PASS="eligible_for_independent_depth_forward";FORWARD_PASS="completed_depth_research_review"
PLAN=dict(min_pairs=30,min_days=3,max_unresolved=.10,min_full_entry_fraction=.90,min_stressed_delta_r=.02,
          min_positive_day_fraction=2/3,model="displayed_snapshot_only_independent_arms")
BASELINE=ex.BASELINE;COLLECTOR_POLICY="aligned_5m_and_15m"


def safe_paths(c):
    root=Path(c["work_dir"])
    if root.is_symlink():raise ValueError("unsafe depth research root")
    root.mkdir(parents=True,exist_ok=True)
    protected=[Path(str(c[k]["db"])+s) for k in ("recording","paper") if c.get(k) for s in ("","-wal","-shm","-journal")]
    for name in (REPORT,STATE,HISTORY,FORWARD_HISTORY,"depth-research.writer-lock.sqlite"):
        p=root/name
        if p.is_symlink() or any(p.resolve()==x.resolve() or (p.exists() and x.exists() and p.samefile(x)) for x in protected):
            raise ValueError("unsafe depth research output")
    return root


def replay_row(db,c,raw,quote,policy,plan,through):
    if raw["seq"]!=quote["seq"] or raw["recorded_ts"]!=quote["ts"]:raise ValueError("depth quote schedule mismatch")
    return dict(ts=quote["ts"],seq=quote["seq"],quote=quote,depth=ex.replay(db,c["symbol"],raw["seq"],raw["recorded_ts"],
        raw["candidate"],raw["recorded_ts"]+review.PURGE_SECONDS,c["recording"]["tick"],policy,plan,through_seq=through))


def validate_rows(rows,quotes,policy,plan):
    if not isinstance(rows,list) or len(rows)!=len(quotes):raise ValueError("depth evidence count mismatch")
    for r,q in zip(rows,quotes):
        if (r["quote"]!=q or r["ts"]!=q["ts"] or r["seq"]!=q["seq"] or set(r["depth"])!={BASELINE,policy}):
            raise ValueError("depth evidence schedule changed")
        fixed=r["depth"][BASELINE]
        for a in r["depth"].values():
            if (a["status"] not in ex.STATES or a["requested_quantity"]!=plan["quantity"]
                    or not all(finite(a[k]) for k in ("entry_quantity","remaining_quantity","scale_out_filled"))
                    or not 0<=a["remaining_quantity"]<=a["entry_quantity"]<=a["requested_quantity"]
                    or not 0<=a["scale_out_filled"]<=a["entry_quantity"]-a["remaining_quantity"]+1e-8
                    or not count(a["fill_count"]) or not count(a["partial_fill_count"]) or a["partial_fill_count"]>a["fill_count"]
                    or any(a[k]!=fixed[k] for k in ("entry_quantity","entry","entry_ts","risk_denom","entry_slippage_points"))):
                raise ValueError("invalid depth matched entry/quantity")
            if a["entry_quantity"]:
                if (not all(finite(a[k]) for k in ("entry","entry_ts","risk_denom","entry_slippage_points"))
                        or not r["ts"]<a["entry_ts"]<=r["ts"]+plan["max_gap_seconds"]
                        or a["entry"]<=0 or a["risk_denom"]<=0 or a["entry_slippage_points"]<0
                        or type(a["partial_lot_compatible"])!=bool):raise ValueError("invalid depth entry")
            elif any(a[k] is not None for k in ("entry","entry_ts","risk_denom","entry_slippage_points","partial_lot_compatible")):
                raise ValueError("unfilled depth entry has evidence")
            if a["status"] in ex.COMPLETE:
                if (a["remaining_quantity"]!=0 or a["entry_quantity"]<=0
                        or not all(finite(a[k]) for k in ("exit_ts","terminal_trigger_ts","net_points_requested","stressed_points_requested","net_r","stressed_r","max_exit_delay_seconds","exit_slippage_points"))
                        or not a["entry_ts"]<=a["terminal_trigger_ts"]<a["exit_ts"]<=r["ts"]+review.PURGE_SECONDS
                        or a["stressed_r"]>a["net_r"]+1e-8 or a["exit_slippage_points"]<0
                        or not math.isclose(a["net_r"],a["net_points_requested"]/a["risk_denom"],rel_tol=1e-9,abs_tol=1e-8)
                        or not math.isclose(a["stressed_r"],a["stressed_points_requested"]/a["risk_denom"],rel_tol=1e-9,abs_tol=1e-8)):
                    raise ValueError("invalid completed depth outcome")
            elif any(a[k] is not None for k in ("exit_ts","net_points_requested","stressed_points_requested","net_r","stressed_r")):
                raise ValueError("unresolved exposure cannot have a completed return")
    return rows


def summarize(rows,policy,recording_cost):
    f=lambda r:r["depth"][BASELINE];m=lambda r:r["depth"][policy];q=lambda r:r["quote"]["outcomes"][policy]
    pairs=[r for r in rows if f(r)["status"] in ex.COMPLETE and m(r)["status"] in ex.COMPLETE]
    qmatched=[r for r in rows if q(r)["status"] in ex.COMPLETE and m(r)["status"] in ex.COMPLETE]
    base=[f(r)["net_r"] for r in pairs];managed=[m(r)["net_r"] for r in pairs];stress=[m(r)["stressed_r"] for r in pairs]
    delta=[b-a for a,b in zip(base,managed)]
    stress_delta=[m(r)["stressed_r"]-f(r)["stressed_r"] for r in pairs]
    days=defaultdict(list)
    for r,x,y in zip(pairs,delta,stress_delta):
        days[datetime.fromtimestamp(r["ts"],review.IST).date().isoformat()].append((x,y))
    daily={k:dict(pairs=len(v),delta_r=math.fsum(x for x,y in v),stressed_delta_r=math.fsum(y for x,y in v)) for k,v in sorted(days.items())}
    full=sum(m(r)["entry_quantity"]==m(r)["requested_quantity"] for r in rows)
    entered=[m(r) for r in rows if m(r)["entry_quantity"]>0]
    completed=[m(r) for r in rows if m(r)["status"] in ex.COMPLETE]
    quote_points=[q(r)["net_r"]*(q(r)["risk"]+recording_cost) for r in qmatched]
    depth_points=[m(r)["net_points_requested"] for r in qmatched]
    n=len(pairs);total=len(rows);unresolved=aq.ratio(total-n,total)
    out=dict(total=total,complete_pairs=n,unresolved_fraction=unresolved,days=len(days),
        full_entries=full,partial_entries=sum(0<a["entry_quantity"]<a["requested_quantity"] for a in entered),
        full_entry_fraction=aq.ratio(full,total),entry_rejections=sum(m(r)["status"]=="entry_rejected" for r in rows),
        unresolved_exposure=sum(m(r)["remaining_quantity"]>0 for r in rows),
        fixed_unresolved_exposure=sum(f(r)["remaining_quantity"]>0 for r in rows),
        exit_partial_fills=sum(a["partial_fill_count"] for a in entered),
        incompatible_partial_lots=sum(a["partial_lot_compatible"] is False for a in entered),
        baseline_outcomes=dict(Counter(f(r)["status"] for r in rows)),managed_outcomes=dict(Counter(m(r)["status"] for r in rows)),
        managed_reasons=dict(Counter(m(r)["reason"] for r in rows if m(r)["reason"] is not None)),
        baseline_mean_r=mean(base) if n else None,managed_mean_r=mean(managed) if n else None,
        managed_stressed_mean_r=mean(stress) if n else None,paired_delta_r=mean(delta) if n else None,
        stressed_delta_r=mean(stress_delta) if n else None,baseline_drawdown_r=aq.drawdown(base),managed_drawdown_r=aq.drawdown(managed),
        quote_depth_pairs=len(qmatched),mean_quote_net_points=mean(quote_points) if qmatched else None,
        mean_depth_net_points_requested=mean(depth_points) if qmatched else None,
        mean_depth_minus_quote_points=mean(b-a for a,b in zip(quote_points,depth_points)) if qmatched else None,
        quote_positive_depth_nonpositive=sum(a>0 and b<=0 for a,b in zip(quote_points,depth_points)),
        quote_positive_depth_unresolved=sum(q(r)["status"] in ex.COMPLETE and q(r)["net_r"]>0 and m(r)["status"] not in ex.COMPLETE for r in rows),
        mean_entry_slippage_points=mean(a["entry_slippage_points"] for a in entered) if entered else None,
        mean_exit_slippage_points_requested=mean(a["exit_slippage_points"] for a in completed) if completed else None,
        mean_max_exit_delay_seconds=mean(a["max_exit_delay_seconds"] for a in completed) if completed else None,daily=daily)
    daily_delta=[x["delta_r"] for x in daily.values()];daily_stress=[x["stressed_delta_r"] for x in daily.values()]
    out["gates"]=dict(paired_sample=n>=PLAN["min_pairs"],paired_days=len(days)>=PLAN["min_days"],
        paired_unresolved=unresolved is not None and unresolved<=PLAN["max_unresolved"],
        full_entry_fraction=out["full_entry_fraction"] is not None and out["full_entry_fraction"]>=PLAN["min_full_entry_fraction"],
        partial_lot_compatible=out["incompatible_partial_lots"]==0,
        positive_stressed_expectancy=out["managed_stressed_mean_r"] is not None and out["managed_stressed_mean_r"]>0,
        stressed_improvement=out["stressed_delta_r"] is not None and out["stressed_delta_r"]>=PLAN["min_stressed_delta_r"],
        drawdown_not_worse=out["managed_drawdown_r"]<=out["baseline_drawdown_r"]+1e-10,
        daily_stability=bool(daily_delta) and sum(x>0 for x in daily_delta)/len(daily_delta)>=PLAN["min_positive_day_fraction"],
        leave_one_day_out=len(daily_stress)>=2 and all(math.fsum(daily_stress)-x>1e-10 for x in daily_stress))
    out["passes"]=all(out["gates"].values())
    return out


def validate_review(s,symbol):
    validate_flags(s,symbol,MODE);plan=ex.validate_plan(s["execution_plan"])
    prior=pr.validate_forward(s["position_campaign"],symbol);w=prior["collector"]
    if (s["plan"]!=PLAN or not w["finalized"] or s["position_campaign_id"]!=prior["campaign_id"]
            or s["selected_policy"]!=prior["selected_policy"] or not finite(s["checked_at"]) or s["checked_at"]<w["checked_at"]):
        raise ValueError("invalid depth review contract")
    validate_rows(s["rows"],prior["matched"],s["selected_policy"],plan)
    return s


def review_projection(s):
    prior=s["position_campaign"];w=prior["collector"];m=summarize(s["rows"],s["selected_policy"],w["contract"]["cost_points"])
    passed=pr.forward_projection(prior)["status"]==pr.FORWARD_PASS and m["passes"]
    return dict(status=PASS if passed else "depth_review_rejected",position_campaign_id=s["position_campaign_id"],
        selected_policy=s["selected_policy"],checked_at=s["checked_at"],start=w["contract"]["start"],end=w["contract"]["end"],
        execution_plan=s["execution_plan"],metrics=m,retrospective_position_campaign=True,**flags())


def run_review(c,plan,*,now=None):
    plan=ex.validate_plan(plan);root=safe_paths(c);symbol=c["symbol"]
    with writer_lease(root/"depth-research"):
        path=root/REPORT;prior=pr.validate_forward(read_object(root/pr.STATE,max_bytes=pr.MAX_BYTES),symbol);w=prior["collector"]
        shadow.ensure_settings(w,c)
        if not w["finalized"]:raise ValueError("complete position campaign before depth review")
        history=root/HISTORY;history.mkdir(exist_ok=True);archive=history/(prior["campaign_id"]+".json")
        if path.exists():validate_review(read_object(path,max_bytes=MAX_BYTES),symbol)
        if archive.exists() or archive.is_symlink():
            old=validate_review(read_object(archive,max_bytes=MAX_BYTES),symbol)
            if old["execution_plan"]!=plan or old["position_campaign"]!=prior:raise ValueError("depth plan already locked for this position campaign")
            if not path.exists() or read_object(path,max_bytes=MAX_BYTES)!=old:write_json(path,old)
            return review_projection(old)
        with closing(shadow.source_connection(c)) as db:
            db.execute("BEGIN");head,head_ts=shadow.head_at(db,symbol);now=shadow.source_now(now,head_ts)
            if now<w["checked_at"] or head<w["cursor"]:raise ValueError("depth review clock or source regressed")
            for seq,fp in ((w["contract"]["start_seq"],w["contract"]["start_fingerprint"]),(w["cursor"],w["cursor_fingerprint"])):
                if shadow.fingerprint(db,symbol,seq)!=fp:raise ValueError("position campaign checkpoint changed")
            rows=[replay_row(db,c,raw,q,prior["selected_policy"],plan,w["cursor"]) for raw,q in zip(w["rows"],prior["matched"])]
        s=validate_review(dict(schema_version=1,mode=MODE,symbol=symbol,plan=PLAN,execution_plan=plan,position_campaign=prior,
                    position_campaign_id=prior["campaign_id"],selected_policy=prior["selected_policy"],checked_at=now,rows=rows,**flags()),symbol)
        write_json(archive,s);write_json(path,s)
        return review_projection(s)


def contract(c,r,now,head,fp):
    w=r["position_campaign"]["collector"]
    return dict(**shadow.settings(c),qualification_sha256=aq.digest(r),qualification_source_sha256=aq.digest(r["position_campaign"]),
        qualification_source_end_seq=w["cursor"],qualification_end_date=datetime.fromtimestamp(w["contract"]["end"],review.IST).date().isoformat(),
        policy=COLLECTOR_POLICY,discovery_version=shadow.VERSION,plan=dict(aq.PLAN),start=now,end=now+shadow.DURATION,
        start_seq=head,start_fingerprint=fp,min_scan_fraction=shadow.MIN_SCAN_FRACTION,depth_collector=FORWARD_MODE)


def validate_forward(s,symbol):
    validate_flags(s,symbol,FORWARD_MODE);r=validate_review(s["review"],symbol);prior=r["position_campaign"]["collector"]
    w=shadow.validate_state(s["collector"],symbol);c=w["contract"]
    if (review_projection(r)["status"]!=PASS or s["campaign_id"]!=w["campaign_id"] or s["selected_policy"]!=r["selected_policy"]
            or c.get("depth_collector")!=FORWARD_MODE or c["policy"]!=COLLECTOR_POLICY or c["qualification_sha256"]!=aq.digest(r)
            or c["qualification_source_sha256"]!=aq.digest(r["position_campaign"]) or c["qualification_source_end_seq"]!=prior["cursor"]
            or c["qualification_end_date"]!=datetime.fromtimestamp(prior["contract"]["end"],review.IST).date().isoformat()
            or any(c[k]!=prior["contract"][k] for k in ("source","tick","cost_points"))
            or not max(r["checked_at"],prior["checked_at"])<=c["start"]<=prior["contract"]["end"]+MAX_AGE):
        raise ValueError("depth forward contract changed")
    quotes=[x["quote"] for x in s["rows"]];matured=[x for x in w["rows"] if x["status"]!="pending"]
    if len(quotes)!=len(matured):raise ValueError("depth forward evidence incomplete")
    common={x["seq"]:x for x in shadow.sample_from_state(w)["rows"]}
    for q,raw in zip(quotes,matured):
        if q["seq"]!=raw["seq"] or q["ts"]!=raw["recorded_ts"] or q["side"]!=raw["candidate"]["side"] or q["model"]!=raw["candidate"]["model"]:
            raise ValueError("depth forward schedule mismatch")
        pr.check_baseline(q["outcomes"][BASELINE],raw,common[q["seq"]],c["cost_points"])
    pr.validate_rows(dict(rows=quotes,total_candidates=w["total_candidates"],purged=w["purged"],skipped_overlap=w["skipped_overlap"]),
        c["start"],c["end"],(BASELINE,s["selected_policy"]),pending=len(w["rows"])-len(matured))
    validate_rows(s["rows"],quotes,s["selected_policy"],r["execution_plan"]);return s


def forward_projection(s):
    w=s["collector"];c=w["contract"];m=summarize(s["rows"],s["selected_policy"],c["cost_points"])
    coverage=min(1,w["eligible_scan_count"]/(shadow.DURATION//60));passed=w["finalized"] and coverage>=shadow.MIN_SCAN_FRACTION and m["passes"]
    return dict(status=FORWARD_PASS if passed else "completed_rejected" if w["finalized"] else "collecting",campaign_id=s["campaign_id"],
        selected_policy=s["selected_policy"],execution_plan=s["review"]["execution_plan"],finalized=w["finalized"],start=c["start"],end=c["end"],
        checked_at=w["checked_at"],cursor=w["cursor"],pending=sum(r["status"]=="pending" for r in w["rows"]),
        scan_fraction=coverage,scan_coverage_gate=coverage>=shadow.MIN_SCAN_FRACTION,metrics=m,**flags())


def fresh_depth(db,symbol,now,tick,plan):
    row=db.execute("SELECT kind,exchange_ts,observed_ts,payload FROM events WHERE symbol=? AND kind IN ('quote','book','feed_reset') ORDER BY seq DESC LIMIT 1",(symbol,)).fetchone()
    if not row or row[0]!="book":return False
    _,ets,ts,raw=row
    try:
        book=json.loads(raw)
        if not 0<=now-ts<=plan["max_gap_seconds"] or not 0<=ts-ets<=plan["max_gap_seconds"] or market_time(book.get("source_exchange_ts",ets),ts)["effective_ts"]!=ets:return False
        ex.book_values(book,tick,ex.dec(plan["quantity_step"]))
        return True
    except (ValueError,KeyError,TypeError,ArithmeticError,AttributeError):return False


def start(c,*,now=None):
    root=safe_paths(c);symbol=c["symbol"]
    with writer_lease(root/"depth-research"):
        path=root/STATE;old=validate_forward(read_object(path,max_bytes=MAX_BYTES),symbol) if path.exists() else None
        if old and not old["collector"]["finalized"]:
            shadow.ensure_settings(old["collector"],c);return forward_projection(old)
        r=validate_review(read_object(root/REPORT,max_bytes=MAX_BYTES),symbol)
        if review_projection(r)["status"]!=PASS:raise ValueError("no passing depth review")
        if old and aq.digest(old["review"])==aq.digest(r):
            shadow.ensure_settings(old["collector"],c);return forward_projection(old)
        history=root/FORWARD_HISTORY;history.mkdir(exist_ok=True)
        for p in history.glob("*.json"):
            if aq.digest(validate_forward(read_object(p,max_bytes=MAX_BYTES),symbol)["review"])==aq.digest(r):
                raise ValueError("depth review already used")
        prior=r["position_campaign"]["collector"];shadow.ensure_settings(prior,c)
        with closing(shadow.source_connection(c)) as db:
            db.execute("BEGIN");head,head_ts=shadow.head_at(db,symbol);now=shadow.source_now(now,head_ts)
            if (not max(prior["checked_at"],r["checked_at"])<=now<=prior["contract"]["end"]+MAX_AGE
                    or (old and now<old["collector"]["checked_at"]) or head<prior["cursor"]
                    or shadow.fingerprint(db,symbol,prior["cursor"])!=prior["cursor_fingerprint"] or not fresh_depth(db,symbol,now,c["recording"]["tick"],r["execution_plan"])):
                raise ValueError("depth review or source is stale or incompatible")
            k=contract(c,r,now,head,shadow.fingerprint(db,symbol,head))
        s=validate_forward(dict(schema_version=1,mode=FORWARD_MODE,symbol=symbol,review=r,collector=shadow.new_state(k),
                   campaign_id=aq.digest(k),selected_policy=r["selected_policy"],rows=[],**flags()),symbol)
        if old:
            archive=history/(old["campaign_id"]+".json")
            if archive.exists() and read_object(archive,max_bytes=MAX_BYTES)!=old:raise ValueError("depth archive conflict")
            if not archive.exists():write_json(archive,old)
        write_json(path,s);return forward_projection(s)


def update(c,*,now=None):
    root=safe_paths(c)
    with writer_lease(root/"depth-research"):
        path=root/STATE;s=validate_forward(read_object(path,max_bytes=MAX_BYTES),c["symbol"]);w=s["collector"];shadow.ensure_settings(w,c)
        if not w["finalized"]:
            with closing(shadow.source_connection(c)) as db:
                db.execute("BEGIN");shadow.advance_in_connection(db,c,w,now=now)
                existing={x["seq"] for x in s["rows"]};common={x["seq"]:x for x in shadow.sample_from_state(w)["rows"]}
                for raw in w["rows"]:
                    if raw["status"]!="pending" and raw["seq"] not in existing:
                        q=pr.matched_row(db,c,raw,common[raw["seq"]],(BASELINE,s["selected_policy"]),w["cursor"])
                        s["rows"].append(replay_row(db,c,raw,q,s["selected_policy"],s["review"]["execution_plan"],w["cursor"]))
            validate_forward(s,c["symbol"]);write_json(path,s)
        return forward_projection(s)


def read_report(directory,symbol):
    result=dict(status="not_configured" if directory is None else "missing",review=None,forward=None,**flags())
    if directory is None:return result
    root=Path(directory)
    for name,key,validator,projector in ((REPORT,"review",validate_review,review_projection),(STATE,"forward",validate_forward,forward_projection)):
        p=root/name
        if not p.exists() and not p.is_symlink():continue
        try:result[key]=projector(validator(read_object(p,max_bytes=MAX_BYTES),symbol))
        except ERRORS:result[key]=dict(status="unavailable",**flags())
    result["status"]="available" if any(result[k] and result[k]["status"]!="unavailable" for k in ("review","forward")) else "unavailable" if any(result[k] for k in ("review","forward")) else "missing"
    return result


def main():
    from automation_config import load
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--config",required=True);p.add_argument("--plan")
    g=p.add_mutually_exclusive_group(required=True)
    for option in ("review","start","update","watch","status"):g.add_argument("--"+option,action="store_true")
    a=p.parse_args()
    if bool(a.review)!=bool(a.plan):p.error("--review requires --plan; other commands use the locked plan")
    try:
        while True:
            c=load(a.config)
            if a.review:r=run_review(c,read_object(Path(a.plan)))
            elif a.start:r=start(c)
            elif a.status:r=read_report(c["work_dir"],c["symbol"])
            else:r=update(c)
            print(json.dumps(r,allow_nan=False),flush=True)
            if not a.watch or r["finalized"]:return
            time.sleep(60)
    except KeyboardInterrupt:return
    except ERRORS as exc:p.error(str(exc))


if __name__=="__main__":main()
