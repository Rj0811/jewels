"""Offline snapshot-depth and transaction-cost attribution for recorded signals."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import math
import os
from pathlib import Path
import sqlite3
from statistics import mean
import tempfile

from fills import simulate_fill
from clock import market_time
from production_status import finite, count, read_object, flag_contract
from regime_attribution import REGIMES, VOLATILITIES

MODE="offline_execution_feasibility"
MAX_CANDIDATES=1000
MAX_REPORT_BYTES=16*1024*1024
COMPLETE={"target","stop","timeout"}
STATES=COMPLETE|{"entry_unfilled","exit_unfilled","censored","invalid"}
FIELDS=("mid_gross_points","spread_points","depth_slippage_points","gross_fill_points",
        "taker_fee_points","net_points","maker_fee_only_net_points","stress_fee_net_points")
KEYS={"quantities","maker_rate","taker_rate","stress_taker_rate","verified_linear_quote_settlement",
      "verified_book_quantity_units","horizon_seconds","max_gap_seconds","entry_latency_seconds","min_complete"}


def validate_plan(p):
    if not isinstance(p,dict) or set(p)!=KEYS:
        raise ValueError("explicit feasibility settings required")
    if p["verified_linear_quote_settlement"] is not True or p["verified_book_quantity_units"] is not True:
        raise ValueError("verify linear quote settlement and contract quantity units first")
    q=p["quantities"]
    if (not isinstance(q,list) or not 1<=len(q)<=8 or
        any(not finite(x) or not 0<x<=1e9 for x in q) or q!=sorted(set(q))):
        raise ValueError("quantities must be ascending, unique, positive book units (1..8 sizes)")
    if (any(not finite(p[k]) or not 0<=p[k]<1 for k in ("maker_rate","taker_rate","stress_taker_rate"))
        or p["stress_taker_rate"]<p["taker_rate"]):
        raise ValueError("invalid nonnegative decimal fee rates")
    if (not finite(p["horizon_seconds"]) or not 0<p["horizon_seconds"]<=3600
        or not finite(p["max_gap_seconds"]) or not 0<p["max_gap_seconds"]<=5
        or not finite(p["entry_latency_seconds"]) or not 0<=p["entry_latency_seconds"]<p["max_gap_seconds"]
        or type(p["min_complete"])!=int or not 1<=p["min_complete"]<=MAX_CANDIDATES):
        raise ValueError("invalid horizon, latency, gap or sample minimum")
    return p


def bounds(start,end):
    if not finite(start) or not finite(end) or not 0<start<end or end-start>31*86400:
        raise ValueError("require a bounded UTC epoch window of at most 31 days")


def candidate_valid(p,received):
    try:
        side=p["side"];sign=1 if side=="BUY" else -1
        e,t,s=(p[k] for k in ("entry_reference","target_reference","stop_reference"))
        return (side in ("BUY","SELL") and isinstance(p["model"],str) and 0<len(p["model"])<=80
                and all(finite(x) and x>0 for x in (e,t,s,p["trigger_ts"],p["observed_ts"]))
                and p["trigger_ts"]<=p["observed_ts"]<=received and
                received-p["observed_ts"]<=5 and sign*(t-e)>0 and sign*(e-s)>0)
    except (KeyError,TypeError):
        return False


def book_prices(book):
    # Validate both depth sides even before the entry latency expires.
    simulate_fill("BUY",1,book["buy"],book["sell"])
    bid=max(float(x["price"]) for x in book["buy"] if float(x["size"])>0)
    ask=min(float(x["price"]) for x in book["sell"] if float(x["size"])>0)
    if not all(finite(x) for x in (bid,ask)) or bid>=ask:
        raise ValueError("invalid book")
    return bid,ask


def fill(book,side,qty):
    result=simulate_fill(side,qty,book["buy"],book["sell"])
    return float(result["average_price"]) if result["complete"] else None


def simulate(candidate,received,events,plan,end):
    """Identical entry/exit quote benchmark for every size; no partial positions."""
    validate_plan(plan)
    sizes=plan["quantities"]
    rows=[dict(quantity=q,status="censored",reason="insufficient_forward_books",
               entry_filled=False,entry_ts=None,exit_ts=None) for q in sizes]
    if not candidate_valid(candidate,received):
        return [dict(r,status="invalid",reason="invalid_candidate") for r in rows]
    side=candidate["side"];sign=1 if side=="BUY" else -1
    exit_side="SELL" if sign==1 else "BUY"
    target=sign*(candidate["target_reference"]-candidate["entry_reference"])
    stop=sign*(candidate["entry_reference"]-candidate["stop_reference"])
    gap=plan["max_gap_seconds"];ready=received+plan["entry_latency_seconds"]
    last=received;last_exchange=None;last_source=None;entry=None;entry_mid=None;entry_ts=None
    entries={}
    for kind,exchange,ts,book in events:
        if ts>=end:
            break
        reason=None
        if kind=="feed_reset":
            reason="feed_reset"
        elif kind=="quote":
            reason="quote_without_depth"
        elif not finite(ts) or not finite(exchange) or ts<last or not 0<=ts-exchange<=gap:
            reason="stale_or_unordered_book"
        elif ts==received and entry is None:
            continue
        elif ts<=last or ts-last>gap or (last_exchange is not None and
                (exchange<=last_exchange or exchange-last_exchange>gap)):
            reason="book_gap_or_regression"
        else:
            try:
                source=book.get("source_exchange_ts",exchange)
                if (not finite(source) or market_time(source,ts)["effective_ts"]!=exchange or
                    (last_source is not None and (source<=last_source or source-last_source>gap))):
                    raise ValueError("source timestamp gap or regression")
                bid,ask=book_prices(book)
            except (ValueError,KeyError,TypeError,ArithmeticError,AttributeError):
                reason="invalid_book"
        if reason:
            for r in rows:
                if r["status"]=="censored":r["reason"]=reason
            break
        last,last_exchange,last_source=ts,exchange,source
        mid=(bid+ask)/2
        if entry is None:
            if exchange<=received or exchange<ready:
                if ts-received>gap:
                    for r in rows:r["reason"]="entry_expired"
                    break
                continue
            if ts-received>gap:
                for r in rows:r["reason"]="entry_expired"
                break
            entry=ask if sign==1 else bid
            entry_mid=mid;entry_ts=ts
            for r in rows:
                px=fill(book,side,r["quantity"])
                if px is None:
                    r.update(status="entry_unfilled",reason="insufficient_entry_depth")
                else:
                    r.update(entry_filled=True,entry_ts=ts)
                    entries[r["quantity"]]=px
            if not entries:break
            continue
        exit_quote=bid if sign==1 else ask
        quote_pnl=sign*(exit_quote-entry)
        status=("timeout" if ts-entry_ts>=plan["horizon_seconds"] else "target" if quote_pnl>=target
                else "stop" if quote_pnl<=-stop else None)
        if status is None:continue
        for r in rows:
            qty=r["quantity"]
            if qty not in entries:continue
            x=fill(book,exit_side,qty)
            if x is None:
                r.update(status="exit_unfilled",reason="insufficient_exit_depth")
                continue
            en=entries[qty]
            gross=sign*(x-en)
            mid_gross=sign*(mid-entry_mid)
            spread=mid_gross-quote_pnl
            depth=quote_pnl-gross
            fees=(en+x)*plan["taker_rate"]
            r.update(status=status,reason=None,exit_ts=ts,entry_price=en,exit_price=x,
                     mid_gross_points=mid_gross,spread_points=spread,depth_slippage_points=depth,
                     gross_fill_points=gross,taker_fee_points=fees,net_points=gross-fees,
                     maker_fee_only_net_points=gross-(en+x)*plan["maker_rate"],
                     stress_fee_net_points=gross-(en+x)*plan["stress_taker_rate"])
        break
    return rows


def metrics(rows,minimum):
    n=Counter(r["status"] for r in rows)
    closed=[r for r in rows if r["status"] in COMPLETE]
    return dict(total=len(rows),entry_filled=sum(r["entry_filled"] for r in rows),
                complete=len(closed),statuses={k:n[k] for k in sorted(STATES)},
                sample_minimum_met=len(closed)>=minimum,
                positive_net=sum(r["net_points"]>0 for r in closed),
                **{"mean_"+k:mean(r[k] for r in closed) if closed else None for k in FIELDS})


def summarize(rows,plan):
    out=[]
    smallest={r["seq"]:r for r in rows if r["quantity"]==plan["quantities"][0] and r["status"] in COMPLETE}
    for qty in plan["quantities"]:
        selected=[r for r in rows if r["quantity"]==qty]
        by_model=defaultdict(list);by_regime=defaultdict(list);by_volatility=defaultdict(list)
        for r in selected:
            by_model[r["model"]].append(r);by_regime[r["regime"]].append(r);by_volatility[r["volatility"]].append(r)
        pair=[r["net_points"]-smallest[r["seq"]]["net_points"] for r in selected
              if r["status"] in COMPLETE and r["seq"] in smallest]
        out.append(dict(quantity=qty,overall=metrics(selected,plan["min_complete"]),
                        paired_to_smallest=dict(count=len(pair),mean_net_delta_points=mean(pair) if pair else None),
                        models={k:metrics(v,plan["min_complete"]) for k,v in sorted(by_model.items())},
                        regimes={k:metrics(v,plan["min_complete"]) for k,v in sorted(by_regime.items())},
                        volatility={k:metrics(v,plan["min_complete"]) for k,v in sorted(by_volatility.items())}))
    return out


def run(path,symbol,plan,*,start,end):
    validate_plan(plan);bounds(start,end)
    if not isinstance(symbol,str) or not symbol.strip():raise ValueError("invalid symbol")
    rows=[];seen=set();duplicates=0
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:raise ValueError("database integrity failed")
        prefix=db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE symbol=?",(symbol,)).fetchone()[0]
        candidates=db.execute("SELECT seq,observed_ts,payload FROM events WHERE symbol=? AND kind='candidate' "
                              "AND observed_ts>=? AND observed_ts<? AND seq<=? ORDER BY seq LIMIT ?",
                              (symbol,start,end,prefix,MAX_CANDIDATES+1)).fetchall()
        if len(candidates)>MAX_CANDIDATES:raise ValueError("candidate limit exceeded; narrow window")
        for seq,ts,raw in candidates:
            p=json.loads(raw)
            if not isinstance(p,dict):p={}
            valid=candidate_valid(p,ts)
            key=(p["model"],p["side"],p["trigger_ts"]) if valid else None
            if valid and key in seen:
                duplicates+=1;continue
            if valid:seen.add(key)
            # Runtime emits intelligence immediately after candidate at the same
            # receipt timestamp. Match exactly that adjacent same-snapshot record.
            regime=volatility="unknown"
            following=db.execute("SELECT kind,observed_ts,payload FROM events WHERE symbol=? AND seq>? AND seq<=? ORDER BY seq LIMIT 1",(symbol,seq,prefix)).fetchone()
            if valid and following and following[0]=="intelligence" and following[1]==ts:
                context=json.loads(following[2])
                if not isinstance(context,dict):context={}
                c=context.get("candidate") or {};facts=context.get("facts") or {}
                if isinstance(c,dict) and isinstance(facts,dict) and tuple(c.get(k) for k in ("model","side","trigger_ts"))==key:
                    if facts.get("regime") in REGIMES:regime=facts["regime"]
                    if facts.get("volatility") in VOLATILITIES:volatility=facts["volatility"]
            events=db.execute("SELECT kind,exchange_ts,observed_ts,payload FROM events WHERE symbol=? "
                              "AND seq>? AND seq<=? AND kind IN ('book','quote','feed_reset') ORDER BY seq",(symbol,seq,prefix))
            outcomes=simulate(p,ts,((k,e,t,json.loads(b)) for k,e,t,b in events),plan,end)
            for r in outcomes:
                r.update(seq=seq,observed_ts=ts,model=p["model"] if valid else "unknown",
                         regime=regime,volatility=volatility)
                rows.append(r)
    return dict(schema_version=1,mode=MODE,symbol=symbol,start=start,end=end,through_seq=prefix,
                plan=plan,duplicate_records=duplicates,rows=rows,summary=summarize(rows,plan),
                independent_overlapping_observations=True,execution_enabled=False,live_probability=None,
                live_trading_ready=False,completeness_verified=False)


def read_report(path,symbol):
    result=dict(status="unavailable",execution_enabled=False)
    if path is None:return dict(result,status="not_configured")
    path=Path(path)
    if not path.exists() and not path.is_symlink():return dict(result,status="missing")
    try:
        r=read_object(path,max_bytes=MAX_REPORT_BYTES);flag_contract(r,MODE,symbol)
        p=validate_plan(r["plan"]);bounds(r["start"],r["end"])
        if r["completeness_verified"] is not False or r["independent_overlapping_observations"] is not True:
            raise ValueError("invalid evidence flags")
        seen=set();by_seq=defaultdict(set)
        if not count(r["through_seq"]) or not count(r["duplicate_records"]) or len(r["rows"])>MAX_CANDIDATES*len(p["quantities"]):
            raise ValueError("invalid counts")
        for row in r["rows"]:
            seq=row["seq"];q=row["quantity"];state=row["status"]
            if (not count(seq) or not 0<seq<=r["through_seq"] or q not in p["quantities"] or (seq,q) in seen
                or not finite(row["observed_ts"]) or not r["start"]<=row["observed_ts"]<r["end"]
                or state not in STATES or type(row["entry_filled"])!=bool
                or not isinstance(row["model"],str) or not 0<len(row["model"])<=80
                or row["regime"] not in REGIMES or row["volatility"] not in VOLATILITIES):
                raise ValueError("invalid row")
            seen.add((seq,q));by_seq[seq].add(q)
            if row["entry_filled"] != (state in COMPLETE or state=="exit_unfilled" or (state=="censored" and row["entry_ts"] is not None)):
                raise ValueError("invalid fill status")
            if row["entry_filled"] and (not finite(row["entry_ts"]) or not row["observed_ts"]<row["entry_ts"]<r["end"]):
                raise ValueError("invalid entry time")
            if state in COMPLETE:
                if (not all(finite(row[k]) for k in (*FIELDS,"entry_price","exit_price","exit_ts")) or
                    min(row["entry_price"],row["exit_price"])<=0 or not row["entry_ts"]<row["exit_ts"]<r["end"] or
                    min(row["spread_points"],row["depth_slippage_points"])<-1e-8 or row["reason"] is not None):
                    raise ValueError("invalid closed row")
                gross=row["gross_fill_points"];notional=row["entry_price"]+row["exit_price"]
                checks=[(gross,row["mid_gross_points"]-row["spread_points"]-row["depth_slippage_points"]),
                        (row["taker_fee_points"],notional*p["taker_rate"]),(row["net_points"],gross-row["taker_fee_points"]),
                        (row["maker_fee_only_net_points"],gross-notional*p["maker_rate"]),
                        (row["stress_fee_net_points"],gross-notional*p["stress_taker_rate"])]
                if any(not math.isclose(a,b,rel_tol=1e-9,abs_tol=1e-8) for a,b in checks):
                    raise ValueError("inconsistent costs")
            elif any(k in row for k in FIELDS) or row["exit_ts"] is not None or not isinstance(row["reason"],str):
                raise ValueError("unresolved outcome has P&L")
        if any(v!=set(p["quantities"]) for v in by_seq.values()) or len(by_seq)+r["duplicate_records"]>MAX_CANDIDATES:
            raise ValueError("incomplete size grid")
        if summarize(r["rows"],p)!=r["summary"]:raise ValueError("summary mismatch")
        return dict(status="ready",settings=dict(start=r["start"],end=r["end"],plan=p),
                    summary=r["summary"],through_seq=r["through_seq"],duplicate_records=r["duplicate_records"],execution_enabled=False)
    except (OSError,ValueError,TypeError,KeyError,AttributeError,ArithmeticError):
        return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True);mode.add_argument("--config");mode.add_argument("--db")
    parser.add_argument("--symbol",default="XAUTUSD");parser.add_argument("--plan",required=True)
    parser.add_argument("--start",required=True,type=float);parser.add_argument("--end",required=True,type=float);parser.add_argument("--out")
    a=parser.parse_args()
    try:
        plan=json.loads(Path(a.plan).read_text())
        if a.config:
            from automation_config import load
            c=load(a.config);path=c["recording"]["db"];symbol=c["symbol"]
            if a.symbol!="XAUTUSD":raise ValueError("config supplies symbol")
            out=Path(a.out) if a.out else c["work_dir"]/"execution-feasibility.json"
        else:
            if not a.out:raise ValueError("--db requires --out")
            path,symbol,out=a.db,a.symbol,Path(a.out)
        if out.exists() or out.is_symlink():raise ValueError("choose a new output path")
        r=run(path,symbol,plan,start=a.start,end=a.end)
        raw=json.dumps(r,allow_nan=False,separators=(",",":"))
        if len(raw.encode())>MAX_REPORT_BYTES:raise ValueError("report exceeds size cap")
        with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=out.parent,delete=False) as f:
            temp=Path(f.name)
            try:f.write(raw)
            except BaseException:
                f.close();temp.unlink(missing_ok=True);raise
        try:os.link(temp,out)
        finally:temp.unlink(missing_ok=True)
        print(json.dumps(r["summary"]))
    except (ValueError,TypeError,KeyError,OSError,ArithmeticError,sqlite3.Error) as e:
        parser.error(str(e))


if __name__=="__main__":main()
