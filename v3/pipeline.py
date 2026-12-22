"""Journal-driven research integration. No automatic entries."""
from collections import deque
import math
from engine import Engine, Trade
from liquidity import Liquidity
from regime import Bar, classify
from structure import structure, alignment
from evidence import evidence
from auction import profile
from strategy import evaluate

class Pipeline:
    def __init__(self,symbol,tick_size,profile_seconds=900,*,target=10.0,stop=5.0,cost_points=0.0,max_spread=1.0):
        if not all(math.isfinite(v) and v>0 for v in (target,stop,max_spread)) or not math.isfinite(cost_points) or cost_points<0:
            raise ValueError('invalid strategy settings')
        self.strategy_settings=dict(target=target,stop=stop,cost_points=cost_points,max_spread=max_spread)
        self.symbol=symbol
        self.tick=tick_size
        self.profile_seconds=profile_seconds
        self.engine=Engine(target=target,stop=stop,max_spread=max_spread)
        self.depth=Liquidity(tick_size)
        self.bars={60:deque(maxlen=500),300:deque(maxlen=500)}
        self.last_seq=0
        self.now=0
        self.started=None
        self.previous_regime=None
        self.last_regime_bar=None
        self.current_regime=None
    def reset(self):
        self.engine.reset_feed()
        self.depth.reset()
        for b in self.bars.values():
            b.clear()
        self.started=None
        self.previous_regime=None
        self.current_regime=None
        self.last_regime_bar=None
    def ingest(self,event):
        if event["symbol"]!=self.symbol or event["seq"]<=self.last_seq:
            raise ValueError("wrong symbol or replay sequence")
        now=event["observed_ts"]
        ts=event["exchange_ts"]
        if now<self.now:
            self.reset()
            raise ValueError("observation clock reversed")
        self.now=now
        self.last_seq=event["seq"]
        p=event["payload"]
        kind=event["kind"]
        try:
            if kind=="feed_reset":
                self.reset()
                return
            if kind in ("trade","book","quote") and not 0<=now-ts<=30:
                raise ValueError("stale or future market event")
            if kind=="trade":
                self.engine.trade(Trade(ts,float(p["price"]),float(p["size"]),p["side"]))
                if self.started is None:
                    self.started=now
            elif kind=="book":
                self.depth.ingest(ts,p["buy"],p["sell"])
                self.engine.quote(ts,max(float(x["price"]) for x in p["buy"] if float(x["size"])>0),
                                  min(float(x["price"]) for x in p["sell"] if float(x["size"])>0))
            elif kind=="quote":
                self.engine.quote(ts,float(p["bid"]),float(p["ask"]))
            elif kind=="bar":
                interval=p["interval"]
                if interval not in self.bars or ts+interval>now:
                    raise ValueError("unsupported or unclosed bar")
                b=Bar(ts,*[float(p[k]) for k in ("open","high","low","close")])
                if self.bars[interval] and ts<=self.bars[interval][-1].ts:
                    raise ValueError("unordered bar")
                self.bars[interval].append(b)
                if interval==60:
                    self.previous_regime=self.current_regime
                    self.current_regime=classify(self.bars[60],now)
                    self.last_regime_bar=ts
        except (KeyError,TypeError,ValueError,OverflowError):
            self.reset()
            raise
    def snapshot(self):
        now=self.now
        base=self.engine.snapshot(now)
        result={"symbol":self.symbol,"observed_ts":now,"market":base,
                "decision":"WAIT","candidate":None,"probability":None}
        if self.started is None or now-self.started<self.profile_seconds or not base["quote_fresh"]:
            result["reason"]="warming up or stale quote"
            return result
        trades=list(self.engine.trades)
        if not trades or len(trades)>=self.engine.trades.maxlen or trades[0].ts>now-self.profile_seconds+30:
            result["reason"]="insufficient retained trade coverage"
            return result
        r=classify(self.bars[60],now)
        s=structure(self.bars[60],now)
        higher=structure(self.bars[300],now,interval=300)
        e=evidence(trades,now,self.tick)
        a=profile(trades,now-self.profile_seconds,now,self.tick)
        l=self.depth.snapshot(now)
        decision=evaluate(now=now,quote={"bid":self.engine.bid,"ask":self.engine.ask,"ts":self.engine.quote_ts},
                          regime=r,structure=s,flow=e["current"],evidence=e,auction=a,
                          liquidity=l,previous_regime=self.previous_regime,alignment=alignment(s,higher),**self.strategy_settings)
        if decision["candidate"]:
            decision["candidate"]["observed_ts"]=now
        result.update(decision)
        result.update(regime=r,structure=s,auction=a,evidence=e,liquidity=l)
        return result
