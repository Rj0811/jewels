"""Public feed to journal to pipeline. Research-only CLI."""
import argparse
import asyncio
import json
import logging
import heapq
import math
import time
from clock import market_time, ClockMonitor
from decimal import Decimal
from contracts import discover
from costs import estimate_linear_cost
from delta_feed import timestamp, SYMBOL
URL='wss://public-socket.india.delta.exchange'
from journal import Journal
from pipeline import Pipeline
from paper import Paper
from assistant import explain

class Runtime:
    def __init__(self,journal,symbol,tick,paper=None,*,target=10.0,stop=5.0,cost_points=0.0,entry_latency_seconds=0.25,trade_window=2.5):
        self.journal=journal
        if paper:
            cost_points=paper.spec['cost_per_unit']/paper.spec['point_value']
        if not all(math.isfinite(v) for v in (target,stop,cost_points)) or target<=0 or stop<=0 or cost_points<0:
            raise ValueError('invalid target, stop or cost')
        if (target-cost_points)/(stop+cost_points)<2:
            raise ValueError('incompatible target, stop and costs: minimum net reward/risk is 2')
        self.pipeline=Pipeline(symbol,tick,target=target,stop=stop,cost_points=cost_points,max_spread=paper.limits.max_spread if paper else 1.0)
        self.symbol=symbol
        self.pending={}
        self.trade_buffer=[]
        self.trade_serial=0
        if not math.isfinite(trade_window) or not 0.25<=trade_window<=10:
            raise ValueError('invalid trade reorder window')
        self.trade_window=trade_window
        self.clock=ClockMonitor()
        self.tick=Decimal(str(tick))
        self.last_market_ts={}
        self.last_book_receipt=None
        self.last_book=None
        self.paper=paper
        if not math.isfinite(entry_latency_seconds) or not 0<=entry_latency_seconds<5:
            raise ValueError('invalid entry latency')
        self.entry_latency_seconds=entry_latency_seconds
        self.pending_entry=None
        self.recorded_candidates={f'{p["model"]}:{p["side"]}:{p["trigger_ts"]}' for event in journal.replay(symbol) if event['kind']=='candidate' for p in [event['payload']]}
    def emit(self,kind,ts,payload,now,source_id=None):
        seq=self.journal.append(self.symbol,kind,ts,payload,observed_ts=now,source_id=source_id)
        if seq is None:
            return False
        self.pipeline.ingest(dict(seq=seq,symbol=self.symbol,kind=kind,exchange_ts=ts,
                                  observed_ts=now,payload=payload))
        return True
    def reset(self,reason='session_start'):
        self.clock.reset()
        self.pending.clear()
        discarded_buffered_trades=len(self.trade_buffer)
        self.trade_buffer.clear()
        self.pending_entry=None
        self.last_market_ts.clear()
        self.last_book_receipt=None
        self.last_book=None
        now=time.time()
        self.emit("feed_reset",now,{"reason":reason,"discarded_buffered_trades":discarded_buffered_trades},now)
    def flush_trades(self,now):
        while self.trade_buffer and self.trade_buffer[0][0]<=now-self.trade_window:
            _,_,msg=heapq.heappop(self.trade_buffer)
            self._handle(msg,now)
    def handle(self,msg,now):
        if msg.get('type')=='trades' and msg.get('sy')==self.symbol:
            ts=timestamp(msg['t'])
            market_time(ts,now)
            previous=self.last_market_ts.get('all_trades')
            if previous is not None and ts<previous:
                raise ValueError('trade arrived beyond reorder window')
            if len(self.trade_buffer)>=10000:
                raise ValueError('trade reorder buffer overflow')
            self.trade_serial+=1
            heapq.heappush(self.trade_buffer,(ts,self.trade_serial,dict(msg,source_received_ts=now)))
            self.flush_trades(now)
            return
        self.flush_trades(now)
        self._handle(msg,now)
    def _handle(self,msg,now):
        if msg.get("type")=="trades":
            role={"m":"maker","t":"taker"}[msg["r"]]
            msg=dict(symbol=msg["sy"],type="all_trades",timestamp=msg["t"],buyer_role=role,price=msg["p"],size=msg["s"],trade_id=None,public_trade=True,source_received_ts=msg.get('source_received_ts',now))
        elif msg.get("type")=="ob_l2":
            msg=dict(symbol=msg["sy"],type="l2_orderbook",timestamp=msg["ts"],buy=[dict(price=float(p),size=float(q)) for p,q in msg["b"]],sell=[dict(price=float(p),size=float(q)) for p,q in msg["a"]])
        if msg.get("symbol")!=self.symbol:
            return
        kind=msg.get("type")
        if kind not in ("all_trades","l2_orderbook"):
            return
        ts=timestamp(msg["timestamp"])
        timing=market_time(ts,now)
        raw_ts=ts
        ts=timing["effective_ts"]
        previous=self.last_market_ts.get(kind)
        if previous is not None and (raw_ts<previous or (kind=="l2_orderbook" and raw_ts==previous)):
            raise ValueError("out-of-order market event")
        if self.last_book_receipt is not None and now-self.last_book_receipt>10:
            raise ValueError("book continuity lost")
        if kind=="l2_orderbook":
            self.pipeline.depth._levels(msg["buy"])
            self.pipeline.depth._levels(msg["sell"])
            self.emit("book",ts,{"buy":msg["buy"],"sell":msg["sell"],"source_exchange_ts":raw_ts},now)
            self.last_market_ts[kind]=raw_ts
            self.last_book_receipt=now
            self.last_book={"buy":msg["buy"],"sell":msg["sell"]}
            if self.paper:
                e=self.pipeline.engine
                self.paper.quote({"bid":e.bid,"ask":e.ask,"ts":e.quote_ts},now,book=self.last_book)
                if self.pending_entry:
                    candidate,ready=self.pending_entry
                    if now-candidate["observed_ts"]>5:
                        self.pending_entry=None
                    elif ts>=ready and 0<=now-ts<=5:
                        self.pending_entry=None
                        self.paper.consider(candidate,{"bid":e.bid,"ask":e.ask,"ts":e.quote_ts},now,book=self.last_book)
            return
        role=msg["buyer_role"]
        if role not in ("maker","taker") or (msg.get("trade_id") is None and not msg.get("public_trade")):
            raise ValueError("unverified trade fields")
        raw_price=Decimal(str(msg["price"]))
        size=float(msg["size"])
        if not raw_price.is_finite() or raw_price<=0 or raw_price%self.tick!=0 or not math.isfinite(size) or size<=0:
            raise ValueError("invalid or off-tick trade")
        price=float(raw_price)
        if not self.emit("trade",ts,{"price":price,"size":float(msg["size"]),
                         "side":"buy" if role=="taker" else "sell","source_exchange_ts":raw_ts,**({"source_received_ts":msg["source_received_ts"]} if msg.get("public_trade") else {})},now,str(msg["trade_id"]) if msg["trade_id"] is not None else None):
            return
        self.last_market_ts[kind]=raw_ts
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
    def seed_history(self, history, now):
        # Only seed a fresh pipeline; journal observation time is acquisition time.
        from history import validate_candles
        if any(self.pipeline.bars.values()) or self.pending or self.trade_buffer:
            raise ValueError("history requires fresh pipeline")
        validated={}
        for interval in (60,300):
            rows=history[interval]
            end=int(now//interval)*interval
            validated[interval]=validate_candles(
                [dict(row,time=row["ts"]) for row in rows],
                interval=interval,start=end-len(rows)*interval,end=end)
        for interval, rows in validated.items():
            for row in rows:
                self.emit("bar",row["ts"],dict(row,interval=interval,source="historical_rest"),now)

    async def run(self, *, historical_bootstrap=False):
        import websockets
        delay=1
        while True:
            self.reset()
            try:
                if historical_bootstrap:
                    from history import bootstrap
                    acquired=time.time()
                    history=await asyncio.to_thread(bootstrap,self.symbol,now=acquired)
                    self.seed_history(history,time.time())
                async with websockets.connect(URL,open_timeout=15,ping_interval=20,ping_timeout=20) as ws:
                    await ws.send(json.dumps({"type":"subscribe","payload":{"channels":[
                        {"name":"trades","symbols":[self.symbol]},
                        {"name":"ob_l2","symbols":[self.symbol]}]}}))
                    last=0
                    while True:
                        msg=json.loads(await asyncio.wait_for(ws.recv(),30))
                        if not isinstance(msg,dict):
                            raise ValueError("unexpected message")
                        if msg.get("type")=="error" or msg.get("action")=="error":
                            raise ValueError("subscription rejected")
                        now=time.time()
                        self.clock.observe(now,time.monotonic())
                        self.handle(msg,now)
                        if now-last>=5:
                            snapshot=self.pipeline.snapshot()
                            e=self.pipeline.engine
                            candidate=snapshot["candidate"]
                            if candidate and e.quote_ts is not None and 0<=now-candidate["observed_ts"]<=5:
                                ident=f'{candidate["model"]}:{candidate["side"]}:{candidate["trigger_ts"]}'
                                if ident not in self.recorded_candidates:
                                    self.emit("candidate",candidate["trigger_ts"],candidate,now)
                                    self.recorded_candidates.add(ident)
                                if self.paper and not self.paper.position and self.pending_entry is None and ident not in self.paper.used and self.last_book is not None and 0<=now-self.last_book_receipt<=5:
                                    self.pending_entry=(dict(candidate),now+self.entry_latency_seconds)
                                    snapshot["risk"]={"allowed":False,"reason":"pending simulated entry latency"}
                            if self.paper:
                                snapshot["paper_position"]=self.paper.position
                            report=explain(snapshot)
                            report["observed_ts"]=now
                            self.emit("intelligence",now,report,now)
                            print(json.dumps(snapshot,allow_nan=False),flush=True)
                            last=now
                        delay=1
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.exception("feed interrupted")
            finally:
                self.reset("feed_interrupted")
            await asyncio.sleep(delay)
            delay=min(delay*2,30)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--symbol",default=SYMBOL)
    p.add_argument("--tick",type=Decimal,help="Optional assertion against exchange tick size")
    p.add_argument("--db",default="jewels-v3.sqlite")
    p.add_argument("--paper-config",help="Explicit paper account and contract JSON; omitted means research only")
    p.add_argument("--target",type=float,default=10.0)
    p.add_argument("--stop",type=float,default=5.0)
    p.add_argument("--cost-points",type=float,default=0.0,help="Research-only round-trip cost; paper mode derives cost from contract configuration")
    p.add_argument("--entry-latency",type=float,default=.25)
    p.add_argument("--trade-window",type=float,default=2.5)
    p.add_argument("--historical-bootstrap",action="store_true",help="Opt in to validated REST candle warmup")
    a=p.parse_args()
    contract=discover(a.symbol)
    tick=Decimal(contract['tick_size'])
    if a.tick is not None and a.tick!=tick:
        p.error('configured tick does not match exchange contract')
    logging.info('Verified contract %s tick=%s',a.symbol,tick)
    a.tick=float(tick)
    with Journal(a.db) as j:
        paper=None
        if a.paper_config:
            with open(a.paper_config,encoding="utf-8") as f:
                config=json.load(f)
            if "linear_fee_rate" in config or "slippage_points" in config:
                p.error("dynamic fees require verified linear_cost_estimate configuration")
            estimate=config.pop("linear_cost_estimate",None)
            if estimate is not None:
                if estimate.get("verified_linear_quote_settlement") is not True:
                    p.error("linear payoff and quote settlement must be explicitly verified")
                if "cost_per_unit" in config:
                    p.error("choose explicit cost or linear estimate, not both")
                rate=contract.get("taker_commission_rate")
                if rate is None:
                    p.error("exchange taker commission unavailable")
                result=estimate_linear_cost(entry=estimate["entry"],exit=estimate["exit"],point_value=config["point_value"],taker_rate=rate,slippage_points=estimate.get("slippage_points",0))
                config["cost_per_unit"]=float(result["cost_per_unit"])
                config["linear_fee_rate"]=float(rate)
                config["slippage_points"]=float(estimate.get("slippage_points",0))
                logging.warning("Static paper cost estimate excludes funding and taxes: %s",result)
            paper=Paper(j,a.symbol,**config)
        asyncio.run(Runtime(j,a.symbol,a.tick,paper,target=a.target,stop=a.stop,cost_points=a.cost_points,entry_latency_seconds=a.entry_latency,trade_window=a.trade_window).run(historical_bootstrap=a.historical_bootstrap))
if __name__=="__main__":
    main()
