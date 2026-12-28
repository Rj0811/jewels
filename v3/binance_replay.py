"""Historical Binance trade/depth reference replay; no exchange execution."""
import argparse
import hashlib
from array import array
from bisect import bisect_left
from collections import Counter,defaultdict
from dataclasses import dataclass
from datetime import datetime,timezone
from decimal import Decimal
import math
from pathlib import Path
from statistics import median

from binance_archive import location,records,checksum,dates,SYMBOLS
from historical_import import Candle
from historical_backtest import collect,write_exclusive,hash_object,CODE_FILES
from historical_reporting import summarize
from orderflow import features

RAW=("id","price","qty","quote_qty","time","is_buyer_maker")
AGG=("agg_trade_id","price","quantity","first_trade_id","last_trade_id","transact_time","is_buyer_maker")
KLINE=("open_time","open","high","low","close","volume","close_time","quote_volume","count","taker_buy_volume","taker_buy_quote_volume","ignore")
DEPTH=("timestamp","percentage","depth","notional")
BANDS={Decimal(str(x)) for x in (-5,-4,-3,-2,-1,-.2,.2,1,2,3,4,5)}
POLICIES=("control","delta","depth","delta_depth","stacked_delta_depth")
VERSION="binance-replay-v1"

def numeric(s,positive=False):
    v=Decimal(s)
    if not v.is_finite() or (v<=0 if positive else v<0) or not math.isfinite(float(v)):raise ValueError("invalid number")
    return v

def start_ms(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()*1000)

def parse_depth_time(s):
    dt=datetime.fromisoformat(s)
    if dt.tzinfo is not None:raise ValueError("expected naive UTC archive timestamp")
    return int(dt.replace(tzinfo=timezone.utc).timestamp()*1000)

@dataclass
class Print:
    ts:float
    price:float
    size:float
    side:str

class Tape:
    def __init__(self):
        self.times=array("q");self.prices=array("d");self.sizes=array("d");self.buys=array("b")
        self.minute={};self.id_jumps=0;self.range_jumps=0;self.kind=None
    def append(self,t,p,q,buy):
        self.times.append(t);self.prices.append(float(p));self.sizes.append(float(q));self.buys.append(buy)
        m=t//60000*60000
        if m not in self.minute:self.minute[m]=[p,p,p,p,Decimal(0),Decimal(0),0]
        a=self.minute[m];a[1]=max(a[1],p);a[2]=min(a[2],p);a[3]=p;a[4]+=q;a[5]+=q if buy else 0;a[6]+=1
    def window(self,start,end):
        a,b=bisect_left(self.times,start),bisect_left(self.times,end)
        return [Print(self.times[i]/1000,self.prices[i],self.sizes[i],"buy" if self.buys[i] else "sell") for i in range(a,b)]

def load_tape(path,kind,start):
    tape=Tape();tape.kind=kind;prev_id=prev_ts=prev_last=None
    for r in records(path,RAW if kind=="trades" else AGG):
        raw=kind=="trades";i=int(r["id" if raw else "agg_trade_id"]);t=int(r["time" if raw else "transact_time"])
        if not start<=t<start+86400000 or i<0 or (prev_id is not None and (i<=prev_id or t<prev_ts)):
            raise ValueError("out-of-day, duplicate or unordered trade")
        if prev_id is not None:tape.id_jumps+=i!=prev_id+1
        if not raw:
            first,last=int(r["first_trade_id"]),int(r["last_trade_id"])
            if first<0 or first>last:raise ValueError("invalid aggregate constituent range")
            if prev_last is not None:tape.range_jumps+=first!=prev_last+1
            prev_last=last
        maker=r["is_buyer_maker"].lower()
        if maker not in ("true","false"):raise ValueError("invalid aggressor flag")
        tape.append(t,numeric(r["price"],True),numeric(r["qty" if raw else "quantity"],True),maker=="false")
        prev_id,prev_ts=i,t
    if not tape.times:raise ValueError("empty tape")
    return tape

def load_candles(path,start):
    bars=[];expected={}
    for r in records(path,KLINE):
        t=int(r["open_time"]);o,h,l,c=(numeric(r[k],True) for k in ("open","high","low","close"))
        v=numeric(r["volume"]);buy=numeric(r["taker_buy_volume"]);count=int(r["count"])
        if t!=start+len(bars)*60000 or int(r["close_time"])!=t+59999 or not l<=min(o,c)<=max(o,c)<=h or buy>v or count<0:
            raise ValueError("invalid/missing minute candle")
        expected[t]=[o,h,l,c,v,buy,count];bars.append(Candle(t//1000,*map(float,(o,h,l,c,v))))
    if len(bars)!=1440:raise ValueError("incomplete UTC candle day")
    return bars,expected

def reconcile(tape,expected):
    bad={};counts=Counter()
    for t,row in expected.items():
        actual=tape.minute.get(t)
        reasons=[]
        if actual is None:
            if row[4]!=0 or row[6]!=0:reasons.append("missing_trades")
        else:
            if actual[:4]!=row[:4]:reasons.append("ohlc")
            if actual[4]!=row[4]:reasons.append("volume")
            if actual[5]!=row[5]:reasons.append("taker_buy_volume")
            if tape.kind=="trades" and actual[6]!=row[6]:reasons.append("trade_count")
        if reasons:bad[t]=reasons;counts.update(reasons)
    return bad,dict(minutes=len(expected),matched=len(expected)-len(bad),mismatches=dict(counts),
        id_jump_transitions=tape.id_jumps,constituent_jump_transitions=tape.range_jumps,
        completeness_verified=False)

def load_depth(path,start):
    books={};last=None
    for r in records(path,DEPTH):
        t=parse_depth_time(r["timestamp"]);p=Decimal(r["percentage"])
        if not start<=t<start+86400000 or p not in BANDS or (last is not None and t<last):raise ValueError("invalid depth timestamp/band")
        book=books.setdefault(t,{})
        if p in book:raise ValueError("duplicate depth band")
        book[p]=(numeric(r["depth"]),numeric(r["notional"]));last=t
    if not books:raise ValueError("empty depth archive")
    out={}
    for t,b in books.items():
        if set(b)!=BANDS:out[t]=None;continue
        for side in (-1,1):
            ordered=[b[p] for p in sorted((p for p in b if p*side>0),key=abs)]
            if any(x[0]>y[0] or x[1]>y[1] for x,y in zip(ordered,ordered[1:])):raise ValueError("nonmonotone depth bands")
        out[t]={}
        for p in (Decimal(".2"),Decimal("1"),Decimal("2"),Decimal("3"),Decimal("4"),Decimal("5")):
            bid,ask=b[-p][0],b[p][0];bn,an=b[-p][1],b[p][1]
            out[t][str(p)]=dict(bid=float(bid),ask=float(ask),bid_notional=float(bn),ask_notional=float(an),imbalance=float((bid-ask)/(bid+ask)) if bid+ask else None)
    return out

def bad_between(bad,a,b):
    return any(t in bad for t in range(a//60000*60000, (b-1)//60000*60000+1,60000)) if b>a else False

def evidence(tape,books,book_times,bad,trigger,start,cfg):
    begin=trigger-cfg["window_seconds"]*1000
    f=None;why=None
    if begin<start:why="warmup"
    elif bad_between(bad,begin,trigger):why="unreconciled_feature_minute"
    else:
        prints=tape.window(begin,trigger)
        if not prints or trigger-prints[-1].ts*1000>cfg["max_trade_age_ms"]:why="stale_or_missing_trades"
        else:f=features(prints,trigger/1000,cfg["tick"],window=cfg["window_seconds"],bucket_ticks=cfg["bucket_ticks"],min_volume=cfg["stack_min_volume"])
    j=bisect_left(book_times,trigger)-1;depth=None;age=None
    if j>=0:
        age=trigger-book_times[j]
        if age<=cfg["max_depth_age_ms"]:depth=books[book_times[j]]
    # Session CVD is explicitly from this UTC day only; no cross-venue or missing-minute reconstruction.
    return dict(flow=f,flow_unavailable_reason=why,depth=depth,depth_age_ms=age,
        depth_timestamp_ms=book_times[j] if j>=0 else None,trigger_ms=trigger)

def outcome(tape,c,bad,end,cfg):
    trigger=c["trigger_ts"]*1000;horizon=trigger+cfg["horizon_minutes"]*60000
    def skip(why):return dict(status="skipped",reason=why)
    if horizon>end:return skip("day_boundary")
    j=bisect_left(tape.times,trigger+cfg["latency_ms"])
    if j==len(tape.times) or tape.times[j]>trigger+cfg["latency_ms"]+cfg["max_entry_wait_ms"] or tape.times[j]>=horizon:return skip("no_timely_entry_print")
    entry=tape.prices[j];entry_ms=tape.times[j];sign=1 if c["side"]=="BUY" else -1
    stop=c["structural_stop"];risk=sign*(entry-stop)
    if risk<=0 or stop<=0:return skip("invalid_entry_risk")
    target=entry+sign*2*risk
    if target<=0 or 2*risk<=cfg["cost_points"]:return skip("invalid_target")
    mfe=mae=0.;last=entry_ms;cost=cfg["cost_points"]
    def result(status,why,t,price=None):
        net=sign*(price-entry)-cost if price is not None else None
        return dict(status=status,reason=why,trigger_ts=c["trigger_ts"],entry_ms=entry_ms,exit_ms=t,
            entry=entry,initial_stop=stop,target=target,risk_points=risk,exit_price=price,
            net_points=net,net_r=net/(risk+cost) if net is not None else None,
            mfe_points=mfe,mae_points=mae,ambiguous_candles=0,model=c["model"],side=c["side"])
    if bad_between(bad,trigger,entry_ms+1):return result("censored","unreconciled_entry_minute",horizon)
    k=j
    while k<len(tape.times) and tape.times[k]<horizon:
        t=tape.times[k];price=tape.prices[k]
        if t-last>cfg["max_trade_age_ms"] or bad_between(bad,last,t+1):return result("censored","unreconciled_or_stale_path",horizon)
        if sign*(price-stop)<=0:return result("complete","stop",t,price)
        if sign*(price-target)>=0:return result("complete","target",t,target)
        mfe=max(mfe,sign*(price-entry));mae=max(mae,-sign*(price-entry));last=t;k+=1
    if horizon-last>cfg["max_trade_age_ms"] or bad_between(bad,last,horizon):return result("censored","unreconciled_or_stale_timeout",horizon)
    return result("complete","timeout",horizon,tape.prices[k-1])

def eligible(name,c,e,cfg):
    if name=="control":return None
    f=e["flow"];d=e["depth"];sign=1 if c["side"]=="BUY" else -1
    if name!="depth":
        if f is None or f["delta_fraction"] is None:return "flow_unavailable"
        if sign*f["delta_fraction"]<cfg["delta_threshold"]:return "delta_disagreement"
    if name in ("depth","delta_depth","stacked_delta_depth"):
        if d is None or d["0.2"]["imbalance"] is None:return "depth_unavailable"
        if sign*d["0.2"]["imbalance"]<cfg["depth_threshold"]:return "depth_disagreement"
    if name=="stacked_delta_depth" and not f["buy_stacks" if sign==1 else "sell_stacks"]:return "no_stacked_imbalance"
    return None

def stress(r,cfg):
    if r["status"]!="complete":return r
    net=r["net_points"]+cfg["cost_points"]-cfg["stress_cost_points"]
    return dict(r,net_points=net,net_r=net/(r["risk_points"]+cfg["stress_cost_points"]))

def schedule(ledger,name,cfg):
    trades=[];rejects=defaultdict(list);skips=Counter();blocked=-1;decisions=[]
    for index,row in enumerate(ledger):
        c,e,r=row["candidate"],row["evidence"],row["reference"]
        why=eligible(name,c,e,cfg)
        if why is None and e["trigger_ms"]<=blocked:why="overlap"
        if why is None and r["status"]=="skipped":why=r["reason"]
        if why is not None:
            skips[why]+=1;decisions.append(dict(index=index,disposition=why))
            if r["status"]!="skipped":rejects[why].append(r)
            continue
        trades.append(r);blocked=r["exit_ms"];decisions.append(dict(index=index,disposition="admitted"))
    return dict(decisions=decisions,metrics=summarize(trades),stress_metrics=summarize([stress(t,cfg) for t in trades]),skips=dict(skips),
        rejected_independent={k:dict(metrics=summarize(v),stress_metrics=summarize([stress(t,cfg) for t in v])) for k,v in rejects.items()})

def day_replay(root,symbol,day,cfg,notify=print):
    start=start_ms(day);end=start+86400000
    path=lambda k:location(root,symbol,day,k)[0]
    # Never silently substitute aggregate data for a present corrupt raw file.
    kind="trades" if path("trades").exists() else "aggTrades"
    tape=load_tape(path(kind),kind,start);bars,expected=load_candles(path("klines"),start);bad,audit=reconcile(tape,expected)
    books=load_depth(path("bookDepth"),start);bt=sorted(books)
    # Prefix trade delta by minute for causal, UTC-day CVD; null after first unreconciled minute.
    cvd={};total=Decimal(0);valid=True
    for t in sorted(expected):
        valid=valid and t not in bad
        m=tape.minute.get(t)
        if m is not None:total+=2*m[5]-m[4]
        cvd[t+60000]=float(total) if valid else None
    signals,coverage=collect(bars,start//1000,end//1000,lambda _:None,cfg["tick"])
    ledger=[]
    for _,c in signals:
        trigger=c["trigger_ts"]*1000;e=evidence(tape,books,bt,bad,trigger,start,cfg);e["session_cvd"]=cvd.get(trigger)
        ledger.append(dict(candidate=c,evidence=e,reference=outcome(tape,c,bad,end,cfg)))
    return dict(day=day,symbol=symbol,tape_kind=kind,trade_records=len(tape.times),depth_snapshots=len(bt),
        depth_incomplete=sum(v is None for v in books.values()),median_depth_gap_seconds=median([(b-a)/1000 for a,b in zip(bt,bt[1:])]) if len(bt)>1 else None,
        source_hashes={k:checksum(path(k)) for k in (kind,"klines","bookDepth")},reconciliation=audit,
        unreconciled_minutes={str(k):v for k,v in bad.items()},coverage=coverage,
        policies={k:schedule(ledger,k,cfg) for k in POLICIES},ledger=ledger)

def revision():
    root=Path(__file__).resolve().parent
    return hash_object({n:hashlib.sha256((root/n).read_bytes().replace(b"\r\n",b"\n")).hexdigest()
        for n in (*CODE_FILES,"orderflow.py","binance_archive.py","binance_replay.py")})

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",required=True);p.add_argument("--symbol",choices=SYMBOLS,required=True)
    p.add_argument("--start",required=True);p.add_argument("--end",required=True);p.add_argument("--out",required=True)
    for k,default,typ in (("tick",None,float),("cost-points",None,float),("stress-cost-points",None,float),
        ("window-seconds",120,int),("bucket-ticks",5,int),("stack-min-volume",5.,float),("horizon-minutes",60,int),
        ("latency-ms",250,int),("max-entry-wait-ms",5000,int),("max-trade-age-ms",60000,int),
        ("max-depth-age-ms",45000,int),("delta-threshold",.1,float),("depth-threshold",.1,float)):
        p.add_argument("--"+k,type=typ,default=default,required=default is None)
    a=p.parse_args();cfg={k:v for k,v in vars(a).items() if k not in ("root","symbol","start","end","out")}
    try:
        if any(not math.isfinite(v) or v<=0 for v in cfg.values()) or cfg["stress_cost_points"]<=cfg["cost_points"] or not 0<cfg["delta_threshold"]<=1 or not 0<cfg["depth_threshold"]<=1 or cfg["bucket_ticks"]>100 or cfg["horizon_minutes"]>480 or cfg["window_seconds"]>3600:
            raise ValueError("invalid replay settings")
        out=Path(a.out)
        if out.exists() or out.is_symlink():raise ValueError("report already exists")
        result=[];days=list(dates(a.start,a.end))
        if len(days)>31:raise ValueError("replay at most 31 UTC days per report; use separate batches")
        for day in days:
            print("Replay",a.symbol,day,flush=True);result.append(day_replay(a.root,a.symbol,day,cfg))
        out.parent.mkdir(parents=True,exist_ok=True)
        write_exclusive(out,dict(version=VERSION,revision=revision(),symbol=a.symbol,settings=cfg,days=result,
            execution_enabled=False,live_trading_ready=False,live_probability=None,
            limitations=["Exploratory daily samples; no cross-day warmup, execution or qualification.",
                "Trade prints/aggregate prints are reference prices, not bid/ask fills. No historical bookTicker assumed.",
                "Cumulative percentage-band depth is not a price-level L2 book. Timestamp availability is an archive-time assumption.",
                "Bad reconciliation minutes censor features and outcomes; ID gaps alone do not prove missing executed trades.",
                "Fixed hypothetical round-trip costs; no funding, queue priority or actual slippage. Independent rejected paths overlap."]))
    except (ValueError,OSError,KeyError,ArithmeticError) as exc:p.error(str(exc))
if __name__=="__main__":main()
