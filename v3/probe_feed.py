"""Read-only public feed probe; no credentials, orders or paper positions."""
import argparse
import asyncio
import json
import time
from collections import Counter
from contracts import discover
from journal import Journal
from runtime import Runtime, URL

async def probe(symbol, seconds):
    import websockets
    contract=discover(symbol)
    counts=Counter()
    errors=Counter()
    samples={}
    rejected=[]
    previous={}
    timing={}
    with Journal(":memory:") as j:
        runtime=Runtime(j,symbol,float(contract["tick_size"]))
        async with websockets.connect(URL,open_timeout=15) as ws:
            await ws.send(json.dumps({"type":"subscribe","payload":{"channels":[
                {"name":"trades","symbols":[symbol]},
                {"name":"ob_l2","symbols":[symbol]}]}}))
            deadline=time.monotonic()+seconds
            while time.monotonic()<deadline:
                try:
                    raw=await asyncio.wait_for(ws.recv(),deadline-time.monotonic())
                except asyncio.TimeoutError:
                    break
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
                    break
                try:
                    now=time.time()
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
                    runtime.reset()
                    previous.clear()
        accepted=Counter(e["kind"] for e in j.replay(symbol))
    return dict(symbol=symbol,contract=contract,received=dict(counts),
                accepted=dict(accepted),errors=dict(errors),samples=samples,rejected=rejected,timing=timing,
                basic_feed_check=bool(accepted["trade"] and accepted["book"] and not errors),
                execution_enabled=False)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--symbol",default="XAUTUSD")
    p.add_argument("--seconds",type=int,default=60)
    a=p.parse_args()
    if not 1<=a.seconds<=300:
        p.error("seconds must be 1..300")
    try:
        report=asyncio.run(probe(a.symbol,a.seconds))
    except Exception as exc:
        report=dict(symbol=a.symbol,basic_feed_check=False,error=type(exc).__name__+": "+str(exc),execution_enabled=False)
    print(json.dumps(report,indent=2,default=str))
    raise SystemExit(0 if report["basic_feed_check"] else 1)

if __name__=="__main__":
    main()
