"""Read-only public feed probe; no credentials, orders or paper positions."""
import argparse
import asyncio
import json
import time
from collections import Counter
from contracts import discover
from journal import Journal, writer_lease
from runtime import Runtime, URL

async def probe(symbol, seconds, db=':memory:', trade_window=2.5):
    import websockets
    contract=discover(symbol)
    counts=Counter()
    errors=Counter()
    samples={}
    rejected=[]
    previous={}
    timing={}
    with writer_lease(db), Journal(db) as j:
        initial_seq=max((e["seq"] for e in j.replay(symbol)),default=0)
        runtime=Runtime(j,symbol,float(contract["tick_size"]),trade_window=trade_window)
        runtime.reset()
        deadline=time.monotonic()+seconds
        started=time.monotonic()
        connections=0
        interruptions=0
        connected_seconds=0.0
        backoff=1.0
        discarded_buffered_trades=0
        def reset_interrupted():
            nonlocal discarded_buffered_trades
            discarded_buffered_trades+=len(runtime.trade_buffer)
            runtime.reset('feed_interrupted')
            previous.clear()

        pending_at_end=0
        pending_after_drain=0
        while time.monotonic()<deadline:
            connected_at=None
            try:
                async with websockets.connect(URL,open_timeout=15) as ws:
                    connected_at=time.monotonic()
                    connections+=1
                    await ws.send(json.dumps({"type":"subscribe","payload":{"channels":[
                        {"name":"trades","symbols":[symbol]},
                        {"name":"ob_l2","symbols":[symbol]}]}}))
                    while time.monotonic()<deadline:
                        try:
                            raw=await asyncio.wait_for(ws.recv(),max(0.001,min(0.25,deadline-time.monotonic())))
                        except asyncio.TimeoutError:
                            try:
                                runtime.flush_trades(time.time())
                            except Exception as exc:
                                errors[str(exc)]+=1
                                reset_interrupted()
                            continue
                        msg=json.loads(raw)
                        if not isinstance(msg,dict):
                            errors["non-object message"]+=1
                            continue
                        kind=str(msg.get("type","unknown"))
                        counts[kind]+=1
                        if kind not in samples and len(samples)<20:
                            samples[kind]=msg
                        if kind=="error" or msg.get("action")=="error":
                            errors["subscription error"]+=1
                            raise RuntimeError("subscription error")
                        try:
                            now=time.time()
                            runtime.clock.observe(now,time.monotonic())
                            runtime.handle(msg,now)
                            if kind in ('trades','ob_l2'):
                                previous[kind]=msg
                                from delta_feed import timestamp
                                for field in ('t','ts','lts'):
                                    if field in msg:
                                        age=now-timestamp(msg[field])
                                        key=kind+'.'+field
                                        stat=timing.setdefault(key,dict(count=0,min_age=age,max_age=age,sum_age=0.0))
                                        stat['count']+=1
                                        stat['min_age']=min(stat['min_age'],age)
                                        stat['max_age']=max(stat['max_age'],age)
                                        stat['sum_age']+=age
                        except Exception as exc:
                            errors[type(exc).__name__+": "+str(exc)]+=1
                            if len(rejected)<20:
                                rejected.append(dict(error=str(exc),received_at=time.time(),message=msg,previous_same_type=previous.get(kind),last_market_ts=dict(runtime.last_market_ts)))
                            reset_interrupted()
                    pending_at_end=len(runtime.trade_buffer)
                    await asyncio.sleep(runtime.trade_window)
                    try:
                        runtime.flush_trades(time.time())
                    except Exception as exc:
                        errors[str(exc)]+=1
                        pending_after_drain=len(runtime.trade_buffer)
                        reset_interrupted()
                    else:
                        pending_after_drain=len(runtime.trade_buffer)
                        if pending_after_drain:
                            reset_interrupted()
                break
            except (OSError, asyncio.TimeoutError, websockets.exceptions.ConnectionClosed, RuntimeError) as exc:
                interruptions+=1
                errors[type(exc).__name__+": "+str(exc)]+=1
                reset_interrupted()
            finally:
                if connected_at is not None:
                    connected_seconds+=max(0,min(time.monotonic(),deadline)-connected_at)
            await asyncio.sleep(min(backoff,max(0,deadline-time.monotonic())))
            backoff=min(30,backoff*2)
        accepted=Counter()
        latency=dict(count=0,sum_seconds=0.0,max_seconds=0.0)
        for e in j.replay(symbol,after_seq=initial_seq):
            accepted[e["kind"]]+=1
            if e["kind"]=="trade" and "source_received_ts" in e["payload"]:
                lag=e["observed_ts"]-e["payload"]["source_received_ts"]
                latency["count"]+=1
                latency["sum_seconds"]+=lag
                latency["max_seconds"]=max(latency["max_seconds"],lag)
        latency["mean_seconds"]=latency["sum_seconds"]/latency["count"] if latency["count"] else None
    return dict(symbol=symbol,connections=connections,interruptions=interruptions,connected_seconds=connected_seconds,discarded_buffered_trades=discarded_buffered_trades,elapsed_seconds=time.monotonic()-started,contract=contract,db=db,trade_window=trade_window,buffer_latency=latency,pending_at_end=pending_at_end,pending_after_drain=pending_after_drain,received=dict(counts),
                accepted=dict(accepted),errors=dict(errors),samples=samples,rejected=rejected,timing=timing,
                basic_feed_check=bool(accepted["trade"] and accepted["book"] and not errors and not discarded_buffered_trades and not pending_after_drain and accepted["trade"]==counts["trades"] and accepted["book"]==counts["ob_l2"]),
                execution_enabled=False)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--seconds",type=int,default=60)
    p.add_argument("--db",default=":memory:",help="Optional persistent research journal")
    p.add_argument("--trade-window",type=float,default=2.5)
    a=p.parse_args()
    if not 1<=a.seconds<=3600:
        p.error("seconds must be 1..3600")
    try:
        report=asyncio.run(probe(a.symbol,a.seconds,a.db,a.trade_window))
    except Exception as exc:
        report=dict(symbol=a.symbol,basic_feed_check=False,error=type(exc).__name__+": "+str(exc),execution_enabled=False)
    print(json.dumps(report,indent=2,default=str))
    raise SystemExit(0 if report["basic_feed_check"] else 1)

if __name__=="__main__":
    main()
