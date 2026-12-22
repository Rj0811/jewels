"""Public feed to journal to pipeline. Research-only CLI."""
import argparse
import asyncio
import json
import logging
import time
from delta_feed import timestamp, URL, SYMBOL
from journal import Journal
from pipeline import Pipeline

class Runtime:
    def __init__(self,journal,symbol,tick):
        self.journal=journal
        self.pipeline=Pipeline(symbol,tick)
        self.symbol=symbol
        self.pending={}
    def emit(self,kind,ts,payload,now,source_id=None):
        seq=self.journal.append(self.symbol,kind,ts,payload,observed_ts=now,source_id=source_id)
        if seq is None:
            return False
        self.pipeline.ingest(dict(seq=seq,symbol=self.symbol,kind=kind,exchange_ts=ts,
                                  observed_ts=now,payload=payload))
        return True
    def reset(self):
        self.pending.clear()
        now=time.time()
        self.emit("feed_reset",now,{},now)
    def handle(self,msg,now):
        if msg.get("symbol")!=self.symbol:
            return
        kind=msg.get("type")
        if kind not in ("all_trades","l2_orderbook"):
            return
        ts=timestamp(msg["timestamp"])
        if kind=="l2_orderbook":
            self.emit("book",ts,{"buy":msg["buy"],"sell":msg["sell"]},now)
            return
        role=msg["buyer_role"]
        if role not in ("maker","taker") or msg.get("trade_id") is None:
            raise ValueError("unverified trade fields")
        price=float(msg["price"])
        if not self.emit("trade",ts,{"price":price,"size":float(msg["size"]),
                         "side":"buy" if role=="taker" else "sell"},now,str(msg["trade_id"])):
            return
        for interval in (60,300):
            start=int(ts//interval)*interval
            old=self.pending.get(interval)
            if old and start<old[0]:
                raise ValueError("late trade crosses candle boundary")
            if old and start>old[0]:
                # Discard first partial candle after connecting; never fill gaps synthetically.
                if old[2]:
                    self.emit("bar",old[0],dict(old[1],interval=interval),now)
                self.pending[interval]=(start,dict(open=price,high=price,low=price,close=price),True)
            elif old:
                b=old[1]
                b.update(high=max(b["high"],price),low=min(b["low"],price),close=price)
            else:
                self.pending[interval]=(start,dict(open=price,high=price,low=price,close=price),False)
    async def run(self):
        import websockets
        delay=1
        while True:
            self.reset()
            try:
                async with websockets.connect(URL,open_timeout=15,ping_interval=20,ping_timeout=20) as ws:
                    await ws.send(json.dumps({"type":"subscribe","payload":{"channels":[
                        {"name":"all_trades","symbols":[self.symbol]},
                        {"name":"l2_orderbook","symbols":[self.symbol]}]}}))
                    last=0
                    while True:
                        msg=json.loads(await asyncio.wait_for(ws.recv(),30))
                        if not isinstance(msg,dict):
                            raise ValueError("unexpected message")
                        if msg.get("type")=="error":
                            raise ValueError("subscription rejected")
                        now=time.time()
                        self.handle(msg,now)
                        if now-last>=5:
                            print(json.dumps(self.pipeline.snapshot(),allow_nan=False),flush=True)
                            last=now
                        delay=1
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.exception("feed interrupted")
            finally:
                self.reset()
            await asyncio.sleep(delay)
            delay=min(delay*2,30)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--symbol",default=SYMBOL)
    p.add_argument("--tick",type=float,required=True)
    p.add_argument("--db",default="jewels-v3.sqlite")
    a=p.parse_args()
    with Journal(a.db) as j:
        asyncio.run(Runtime(j,a.symbol,a.tick).run())
if __name__=="__main__":
    main()
