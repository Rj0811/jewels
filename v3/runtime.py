"""Public feed to journal to pipeline. Research-only CLI."""
import argparse
import asyncio
import signal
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
PING_INTERVAL=5
PING_TIMEOUT=5
MESSAGE_IDLE_SECONDS=8
BOOK_IDLE_SECONDS=8
BOOTSTRAP_TIMEOUT=6
REPAIR_RETRY_SECONDS=5
REPAIR_MAX_FAILURES=3
from journal import Journal, writer_lease
from pipeline import Pipeline
from paper import Paper
from assistant import explain
from market_intelligence import assess
from event_calendar import event_risk, load_calendar

class CandleRepairError(ValueError):
    """Invalid repair input; no bars have been written."""

class Runtime:
    def __init__(self,journal,symbol,tick,paper=None,*,target=10.0,stop=5.0,cost_points=0.0,entry_latency_seconds=0.25,trade_window=2.5,supervised=False,paper_max_book_gap=5,event_calendar=None):
        self.journal=journal
        if paper:
            cost_points=paper.spec['cost_per_unit']/paper.spec['point_value']
        if not all(math.isfinite(v) for v in (target,stop,cost_points)) or target<=0 or stop<=0 or cost_points<0:
            raise ValueError('invalid target, stop or cost')
        if (target-cost_points)/(stop+cost_points)<2:
            raise ValueError('incompatible target, stop and costs: minimum net reward/risk is 2')
        self.pipeline=Pipeline(symbol,tick,target=target,stop=stop,cost_points=cost_points,max_spread=paper.limits.max_spread if paper else 1.0)
        self.symbol=symbol
        if event_calendar is not None and event_calendar.symbol!=symbol:
            raise ValueError("calendar symbol mismatch")
        self.event_calendar=event_calendar
        self.pending={}
        self.history_seeded=False
        self.history_repair_enabled=False
        self.deferred_bars={60:{},300:{}}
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
        self.supervisor=None
        if supervised:
            if paper is None:
                raise ValueError("paper supervisor requires paper configuration")
            from forward_supervisor import ForwardSupervisor
            self.supervisor=ForwardSupervisor(paper,dict(tick=tick,target=target,stop=stop,
                entry_latency_seconds=entry_latency_seconds,trade_window=trade_window,
                **({"event_calendar_id":event_calendar.id} if event_calendar else {})),
                max_book_gap=paper_max_book_gap)
        self.last_structure_scan=None
        self.recorded_candidates={f'{p["model"]}:{p["side"]}:{p["trigger_ts"]}' for event in journal.replay(symbol,kinds=('candidate',)) for p in [event['payload']]}
    def record_structure(self, now):
        """Independent research journal; never enters the paper queue."""
        if self.paper is not None or not self.pipeline.bars[60]:
            return
        trigger=self.pipeline.bars[60][-1].ts+60
        if trigger>now or now-trigger>=60 or trigger==self.last_structure_scan:
            return
        # Persisted scan identity prevents repeated observations on restart.
        e=self.pipeline.engine
        # Give the next book update a short opportunity to arrive, then persist
        # the stale-quote rejection rather than silently omit the bar.
        if (e.quote_ts is None or not 0<=now-e.quote_ts<=5) and now-trigger<10:
            return
        try:
            from structure_discovery import scan, VERSION
            identity=f"{VERSION}:{trigger}"
            if self.journal.db.execute("SELECT 1 FROM events WHERE symbol=? AND kind='structure_scan' AND source_id=?", (self.symbol,identity)).fetchone():
                self.last_structure_scan=trigger
                return
            r=scan(self.pipeline.bars[60],self.pipeline.bars[300],now,
                   bid=e.bid,ask=e.ask,quote_ts=e.quote_ts,tick=float(self.tick),
                   cost_points=self.pipeline.strategy_settings["cost_points"],
                   max_spread=self.pipeline.strategy_settings["max_spread"],
                   depth_imbalance=self.pipeline.depth.context_imbalance(now,e.bid,e.ask,e.quote_ts))
            candidates=r.pop("candidates")
            for c in candidates:
                cid=f"{identity}:{c['model']}:{c['side']}"
                if not self.journal.db.execute("SELECT 1 FROM events WHERE symbol=? AND kind='structure_candidate' AND source_id=?", (self.symbol,cid)).fetchone():
                    self.emit("structure_candidate",trigger,c,now,source_id=cid)
            self.emit("structure_scan",trigger,dict(r,candidate_count=len(candidates)),now,source_id=identity)
            self.last_structure_scan=trigger
        except Exception:
            logging.exception("structure discovery scan failed; existing strategies unaffected")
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
        self.history_seeded=False
        self.history_repair_enabled=False
        for bars in self.deferred_bars.values():
            bars.clear()
        discarded_buffered_trades=len(self.trade_buffer)
        self.trade_buffer.clear()
        self.pending_entry=None
        self.last_market_ts.clear()
        self.last_book_receipt=None
        self.last_book=None
        now=time.time()
        if self.supervisor:
            self.supervisor.reset(reason,now)
        self.emit("feed_reset",now,{"reason":reason,"discarded_buffered_trades":discarded_buffered_trades},now)
    def flush_trades(self,now):
        while self.trade_buffer and self.trade_buffer[0][0]<=now-self.trade_window:
            _,_,msg=heapq.heappop(self.trade_buffer)
            self._handle(msg,now)
    def check_paper_time(self,now):
        if self.supervisor:
            try:
                self.supervisor.check_time(now)
            except ValueError:
                self.pending_entry=None
                raise

    def handle(self,msg,now):
        self.check_paper_time(now)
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
        timing=market_time(ts,now,max_age=5 if kind=="l2_orderbook" else 30)
        raw_ts=ts
        ts=timing["effective_ts"]
        previous=self.last_market_ts.get(kind)
        if previous is not None and (raw_ts<previous or (kind=="l2_orderbook" and raw_ts==previous)):
            raise ValueError("out-of-order market event")
        if self.last_book_receipt is not None and now-self.last_book_receipt>10:
            raise ValueError("book continuity lost")
        if kind=="l2_orderbook":
            if self.supervisor:
                try:
                    self.supervisor.before_book(ts,now)
                except ValueError:
                    self.pending_entry=None
                    raise
            self.pipeline.depth._levels(msg["buy"])
            self.pipeline.depth._levels(msg["sell"])
            self.emit("book",ts,{"buy":msg["buy"],"sell":msg["sell"],"source_exchange_ts":raw_ts},now)
            self.last_market_ts[kind]=raw_ts
            self.last_book_receipt=now
            self.last_book={"buy":msg["buy"],"sell":msg["sell"]}
            if self.paper:
                e=self.pipeline.engine
                quote={"bid":e.bid,"ask":e.ask,"ts":e.quote_ts}
                if self.supervisor:
                    self.supervisor.on_book(quote,now,self.last_book)
                    if not self.supervisor.active:
                        self.pending_entry=None
                else:
                    self.paper.quote(quote,now,book=self.last_book)
                if self.pending_entry and not event_risk(self.event_calendar,now)["entry_allowed"]:
                    self.pending_entry=None
                if self.pending_entry:
                    candidate,ready=self.pending_entry
                    if now-candidate["observed_ts"]>5:
                        self.pending_entry=None
                    elif ts>=ready and 0<=now-ts<=5:
                        self.pending_entry=None
                        if self.supervisor:
                            self.supervisor.consider(candidate,quote,now,self.last_book)
                        else:
                            self.paper.consider(candidate,quote,now,book=self.last_book)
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
                    self._complete_bar(interval,old[0],old[1],now)
                self.pending[interval]=(start,dict(open=price,high=price,low=price,close=price),True)
            elif old:
                b=old[1]
                b.update(high=max(b["high"],price),low=min(b["low"],price),close=price)
            else:
                self.pending[interval]=(start,dict(open=price,high=price,low=price,close=price),False)
    def _complete_bar(self, interval, start, ohlc, now):
        payload=dict(ohlc,interval=interval,source="live_trade")
        bars=self.pipeline.bars[interval]
        if not (self.history_seeded or self.history_repair_enabled) or not bars or start==bars[-1].ts+interval:
            self.emit("bar",start,payload,now)
            return
        queue=self.deferred_bars[interval]
        if start<=bars[-1].ts or start in queue or len(queue)>=500:
            raise ValueError("invalid deferred candle sequence")
        queue[start]=payload

    def history_gaps(self):
        """Closed missing ranges before the next live candle; end is exclusive."""
        if not (self.history_seeded or self.history_repair_enabled):
            return {}
        gaps={}
        for interval,pending in self.pending.items():
            bars=self.pipeline.bars[interval]
            if not bars:
                continue
            start=int(bars[-1].ts)+interval
            queue=self.deferred_bars[interval]
            end=min(queue) if queue else pending[0]
            if start<end:
                gaps[interval]=(start,min(end,start+500*interval))
        return gaps

    def reconcile_history(self, interval, start, end, rows, now):
        """Append actual closed REST bars, then drain contiguous deferred live bars."""
        from history import validate_candles
        gap=self.history_gaps().get(interval)
        if not gap or gap[0]!=start or not start<end<=gap[1] or end>now:
            raise CandleRepairError("obsolete or unclosed candle repair")
        try:
            validated=validate_candles([dict(row,time=row["ts"]) for row in rows],
                                       interval=interval,start=start,end=end)
        except (ValueError,KeyError,TypeError,OverflowError) as exc:
            raise CandleRepairError(str(exc)) from exc
        for row in validated:
            self.emit("bar",row["ts"],dict(row,interval=interval,source="historical_rest_repair"),now)
        queue=self.deferred_bars[interval]
        while queue:
            next_ts=self.pipeline.bars[interval][-1].ts+interval
            if next_ts not in queue:
                break
            self.emit("bar",next_ts,queue.pop(next_ts),now)
        logging.info("candle repair complete interval=%ss start=%s end=%s count=%s",interval,start,end,len(validated))

    def release_unrepaired_gap(self, interval, now):
        """Recording-only fallback: retain the actual gap, never invent bars."""
        if self.paper is not None:
            return False
        queue=self.deferred_bars[interval]
        if not queue:
            return False
        start=min(queue)
        logging.warning("candle gap unresolved interval=%ss; resuming at actual live candle %s",interval,start)
        self.emit("bar",start,queue.pop(start),now)
        while queue:
            next_ts=self.pipeline.bars[interval][-1].ts+interval
            if next_ts not in queue:
                break
            self.emit("bar",next_ts,queue.pop(next_ts),now)
        return True

    def seed_history(self, history, now, *, requested_at=None):
        # Only seed a fresh pipeline; journal observation time is acquisition time.
        from history import validate_candles
        if any(self.pipeline.bars.values()) or self.pending or self.trade_buffer:
            raise ValueError("history requires fresh pipeline")
        requested_at=now if requested_at is None else requested_at
        if not math.isfinite(requested_at) or requested_at>now:
            raise ValueError("invalid history acquisition time")
        validated={}
        for interval in (60,300):
            rows=history[interval]
            end=int(requested_at//interval)*interval
            validated[interval]=validate_candles(
                [dict(row,time=row["ts"]) for row in rows],
                interval=interval,start=end-len(rows)*interval,end=end)
        for interval, rows in validated.items():
            for row in rows:
                self.emit("bar",row["ts"],dict(row,interval=interval,source="historical_rest"),now)
        self.history_seeded=True
        logging.info("historical bootstrap complete bars_60=%s bars_300=%s",len(validated[60]),len(validated[300]))

    async def run(self, *, historical_bootstrap=False):
        if self.supervisor:
            self.supervisor.start(time.time(),historical_bootstrap=historical_bootstrap)
        try:
            await self._run_feed(historical_bootstrap=historical_bootstrap)
        finally:
            self.pending_entry=None
            if self.supervisor:
                self.supervisor.finish(time.time())

    async def _run_feed(self, *, historical_bootstrap=False):
        import websockets
        delay=1
        recovery_started=None
        self.reset()
        while True:
            repair_task=None
            retry_at={60:0.0,300:0.0}
            failures={60:0,300:0}
            last_readiness=None
            try:
                if historical_bootstrap:
                    from history import bootstrap
                    acquired=time.time()
                    self.clock.observe(acquired,time.monotonic())
                    try:
                        history=await asyncio.wait_for(asyncio.to_thread(bootstrap,self.symbol,now=acquired),BOOTSTRAP_TIMEOUT)
                    except Exception:
                        if self.paper is not None:
                            raise
                        # A REST outage must not prevent raw recording. Normal
                        # live warmup and continuity gates still apply.
                        logging.warning("historical bootstrap unavailable; recording without seed until next connection",exc_info=True)
                        history=None
                    now=time.time()
                    self.clock.observe(now,time.monotonic())
                    if history is not None:
                        self.seed_history(history,now,requested_at=acquired)
                    self.history_repair_enabled=True
                logging.info("connecting public market feed symbol=%s",self.symbol)
                async with websockets.connect(URL,open_timeout=10,close_timeout=2,ping_interval=PING_INTERVAL,ping_timeout=PING_TIMEOUT) as ws:
                    await ws.send(json.dumps({"type":"subscribe","payload":{"channels":[
                        {"name":"trades","symbols":[self.symbol]},
                        {"name":"ob_l2","symbols":[self.symbol]}]}}))
                    last=0
                    last_receipt=time.monotonic()
                    last_book=last_receipt
                    logging.info("market feed subscribed symbol=%s",self.symbol)
                    while True:
                        try:
                            raw=await asyncio.wait_for(ws.recv(),.25)
                        except asyncio.TimeoutError:
                            raw=None
                        received=time.monotonic()
                        # Check both even when trade/control messages continue.
                        if received-last_receipt>=MESSAGE_IDLE_SECONDS:
                            raise TimeoutError(f"feed idle {received-last_receipt:.2f}s")
                        if received-last_book>=BOOK_IDLE_SECONDS:
                            raise TimeoutError(f"order book stalled {received-last_book:.2f}s")
                        if raw is not None:
                            last_receipt=received
                        msg=json.loads(raw) if raw is not None else {}
                        if not isinstance(msg,dict):
                            raise ValueError("unexpected message")
                        if msg.get("type")=="error" or msg.get("action")=="error":
                            raise ValueError("subscription rejected")
                        now=time.time()
                        self.clock.observe(now,time.monotonic())
                        if raw is not None:
                            previous_book=self.last_market_ts.get("l2_orderbook")
                            self.handle(msg,now)
                            if self.last_market_ts.get("l2_orderbook")!=previous_book:
                                last_book=received
                                delay=1
                                if recovery_started is not None:
                                    logging.info("market feed recovered first valid book after %.2fs",received-recovery_started)
                                    recovery_started=None
                        else:
                            self.check_paper_time(now)
                            self.flush_trades(now)
                        if self.supervisor:
                            self.supervisor.heartbeat(now)
                        if repair_task is not None and repair_task.done():
                            interval,start,end=repair_range
                            failed=False
                            try:
                                rows=repair_task.result()
                            except Exception:
                                logging.warning("candle repair fetch failed; retaining gap",exc_info=True)
                                failed=True
                            else:
                                try:
                                    self.reconcile_history(interval,start,end,rows,now)
                                except CandleRepairError:
                                    logging.warning("invalid candle repair; retaining gap",exc_info=True)
                                    failed=True
                            if failed:
                                failures[interval]+=1
                                retry_at[interval]=time.monotonic()+REPAIR_RETRY_SECONDS
                                if failures[interval]>=REPAIR_MAX_FAILURES and self.release_unrepaired_gap(interval,now):
                                    failures[interval]=0
                            else:
                                failures[interval]=0
                            repair_task=None
                        if historical_bootstrap and repair_task is None:
                            gaps={i:r for i,r in self.history_gaps().items() if time.monotonic()>=retry_at[i]}
                            if gaps:
                                from history import load_range
                                interval,(start,end)=next(iter(gaps.items()))
                                repair_range=(interval,start,end)
                                logging.info("requesting candle repair interval=%ss start=%s end=%s missing=%s",interval,start,end,(end-start)//interval)
                                repair_task=asyncio.create_task(asyncio.to_thread(
                                    load_range,self.symbol,interval=interval,start=start,end=end))
                        if now-last>=5:
                            self.record_structure(now)
                            snapshot=self.pipeline.snapshot()
                            readiness=tuple((k,snapshot["readiness"].get(k)) for k in ("profile_warmup","quote_fresh","trade_coverage","structure_ready","higher_structure_ready","regime_ready","evidence_ready"))
                            if readiness!=last_readiness:
                                logging.info("strategy readiness %s",dict(readiness))
                                last_readiness=readiness
                            snapshot["intelligence_context"]=assess(snapshot,self.pipeline.bars,now,self.event_calendar)
                            calendar_risk=snapshot["intelligence_context"]["event_risk"]
                            if not calendar_risk["entry_allowed"]:
                                self.pending_entry=None
                                snapshot["risk"]={"allowed":False,"reason":calendar_risk["reason"]}
                            e=self.pipeline.engine
                            candidate=snapshot["candidate"]
                            if candidate and e.quote_ts is not None and 0<=now-candidate["observed_ts"]<=5:
                                ident=f'{candidate["model"]}:{candidate["side"]}:{candidate["trigger_ts"]}'
                                if ident not in self.recorded_candidates:
                                    self.emit("candidate",candidate["trigger_ts"],candidate,now)
                                    self.recorded_candidates.add(ident)
                                if calendar_risk["entry_allowed"] and self.paper and not self.paper.position and self.pending_entry is None and ident not in self.paper.used and self.last_book is not None and 0<=now-self.last_book_receipt<=5 and (self.supervisor is None or self.supervisor.can_queue(ident,now)):
                                    self.pending_entry=(dict(candidate,entry_queued_ts=now,entry_ready_ts=now+self.entry_latency_seconds),now+self.entry_latency_seconds)
                                    snapshot["risk"]={"allowed":False,"reason":"pending simulated entry latency"}
                            if self.paper:
                                snapshot["paper_position"]=self.paper.position
                            report=explain(snapshot)
                            report["observed_ts"]=now
                            self.emit("intelligence",now,report,now)
                            print(json.dumps(snapshot,allow_nan=False),flush=True)
                            last=now
            except asyncio.CancelledError:
                raise
            except Exception:
                if recovery_started is None:
                    recovery_started=time.monotonic()
                logging.exception("feed interrupted")
            finally:
                if repair_task is not None:
                    repair_task.cancel()
                    await asyncio.gather(repair_task,return_exceptions=True)
                self.reset("feed_interrupted")
            logging.info("reconnect retry in %ss",delay)
            await asyncio.sleep(delay)
            delay=min(delay*2,30)

def main():
    logging.basicConfig(level=logging.INFO,format="%(asctime)s [%(levelname)s] %(message)s")
    p=argparse.ArgumentParser()
    p.add_argument("--symbol",default=SYMBOL)
    p.add_argument("--tick",type=Decimal,help="Optional assertion against exchange tick size")
    p.add_argument("--db",default="jewels-v3.sqlite")
    p.add_argument("--event-calendar",help="Optional versioned scheduled event JSON; blocks new simulated entries when unknown or high-impact")
    p.add_argument("--paper-config",help="Explicit paper account and contract JSON; omitted means research only")
    p.add_argument("--target",type=float,default=10.0)
    p.add_argument("--stop",type=float,default=5.0)
    p.add_argument("--cost-points",type=float,default=0.0,help="Research-only round-trip cost; paper mode derives cost from contract configuration")
    p.add_argument("--entry-latency",type=float,default=.25)
    p.add_argument("--paper-max-book-gap",type=float,default=5,help="Maximum supervised paper book age/gap in seconds (at most 5)")
    p.add_argument("--trade-window",type=float,default=2.5)
    p.add_argument("--historical-bootstrap",action="store_true",help="Opt in to validated REST candle warmup")
    a=p.parse_args()
    calendar=load_calendar(a.event_calendar,a.symbol) if a.event_calendar else None
    contract=discover(a.symbol)
    tick=Decimal(contract['tick_size'])
    if a.tick is not None and a.tick!=tick:
        p.error('configured tick does not match exchange contract')
    logging.info('Verified contract %s tick=%s',a.symbol,tick)
    a.tick=float(tick)
    with writer_lease(a.db), Journal(a.db) as j:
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
                config["verified_linear_quote_settlement"]=True
                config["slippage_points"]=float(estimate.get("slippage_points",0))
                logging.warning("Static paper cost estimate excludes funding and taxes: %s",result)
            from paper_replay import parse_config
            paper=Paper(j,a.symbol,**parse_config(config))
        asyncio.run(Runtime(j,a.symbol,a.tick,paper,target=a.target,stop=a.stop,cost_points=a.cost_points,entry_latency_seconds=a.entry_latency,trade_window=a.trade_window,supervised=paper is not None,paper_max_book_gap=a.paper_max_book_gap,event_calendar=calendar).run(historical_bootstrap=a.historical_bootstrap))
if __name__=="__main__":
    if hasattr(signal,"SIGBREAK"):
        signal.signal(signal.SIGBREAK,lambda *_: signal.raise_signal(signal.SIGINT))
    main()
