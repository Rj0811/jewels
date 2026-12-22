"""Public Delta India feed. Paper only. No credentials or order endpoints."""
import asyncio
import json
import logging
import time
from engine import Engine, Trade

URL = "wss://socket.india.delta.exchange"
SYMBOL = "XAUTUSD"
log = logging.getLogger(__name__)

def timestamp(value):
    t = float(value)
    if t >= 1e17:
        return t / 1e9
    if t >= 1e14:
        return t / 1e6
    if t >= 1e11:
        return t / 1e3
    return t

class Adapter:
    def __init__(self, engine, symbol=SYMBOL):
        self.engine, self.symbol = engine, symbol
        self.seen = set()
        self.ids = []
        self.messages = 0
        self.rejected = 0

    def handle(self, msg):
        if msg.get("symbol") != self.symbol:
            return
        kind = msg.get("type")
        if kind not in ("all_trades", "l2_orderbook"):
            return
        try:
            ts = timestamp(msg["timestamp"])
            if abs(time.time()-ts)>30:
                raise ValueError("stale or future event")
            if kind == "all_trades":
                # Delta reports buyer_role; taker buyer means aggressive buy.
                role = msg["buyer_role"]
                if role not in ("taker","maker"):
                    raise ValueError("unknown aggressor")
                ident = msg.get("trade_id")
                if ident is None:
                    raise ValueError("missing trade id")
                if ident in self.seen:
                    return
                self.engine.trade(Trade(ts,float(msg["price"]),float(msg["size"]),
                                        "buy" if role=="taker" else "sell"))
                self.seen.add(ident)
                self.ids.append(ident)
                if len(self.ids)>10000:
                    self.seen.discard(self.ids.pop(0))
            else:
                # Full snapshots only; never interpret incremental updates as snapshots.
                bids, asks = msg["buy"], msg["sell"]
                bid = max(float(x["price"]) for x in bids if float(x["size"])>0)
                ask = min(float(x["price"]) for x in asks if float(x["size"])>0)
                self.engine.quote(ts,bid,ask)
            self.messages += 1
        except (KeyError, TypeError, ValueError, OverflowError):
            self.rejected += 1
            self.engine.reset_feed()
            log.warning("Rejected %s message; feed state invalidated",kind)

    async def run(self):
        import websockets
        delay = 1
        while True:
            self.engine.reset_feed()
            try:
                async with websockets.connect(URL,open_timeout=15,ping_interval=20,
                                              ping_timeout=20,max_size=2**20) as ws:
                    await ws.send(json.dumps({"type":"subscribe","payload":{"channels":[
                        {"name":"all_trades","symbols":[self.symbol]},
                        {"name":"l2_orderbook","symbols":[self.symbol]}]}}))
                    while True:
                        raw = await asyncio.wait_for(ws.recv(),timeout=30)
                        msg = json.loads(raw)
                        if isinstance(msg,dict):
                            if msg.get("type")=="error":
                                raise RuntimeError("exchange subscription error")
                            self.handle(msg)
                            delay=1
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Feed disconnected")
            finally:
                self.engine.reset_feed()
            await asyncio.sleep(delay)
            delay=min(delay*2,30)

async def main():
    engine=Engine()
    adapter=Adapter(engine)
    task=asyncio.create_task(adapter.run())
    try:
        while True:
            await asyncio.sleep(5)
            print(json.dumps({"market":adapter.symbol,"accepted":adapter.messages,
                              "rejected":adapter.rejected,**engine.snapshot(time.time())}),flush=True)
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)

if __name__=="__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
