"""Journal-driven research integration. No automatic entries."""
from collections import deque
import math
from engine import Engine, Trade
from liquidity import Liquidity
from regime import Bar, classify
from structure import structure, alignment, closed_suffix
from evidence import evidence, RESEARCH_DEFAULTS, research_settings, research_evidence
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
                if interval not in self.bars or not math.isfinite(ts) or ts%interval or ts+interval>now:
                    raise ValueError("unsupported or unclosed bar")
                b=Bar(ts,*[float(p[k]) for k in ("open","high","low","close")])
                if not all(math.isfinite(v) for v in (b.open,b.high,b.low,b.close)) or not 0<b.low<=min(b.open,b.close)<=max(b.open,b.close)<=b.high:
                    raise ValueError("invalid OHLC")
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
        return self._snapshot()

    def research_snapshot(self):
        """Offline alternatives; never consumed by the runtime's snapshot method."""
        return self._snapshot(comparisons=True)

    def parameter_snapshot(self,variants):
        """Offline-only shared feature calculation; no runtime variant knobs."""
        allowed={"target","stop","cost_points","min_delta_fraction","min_depth_imbalance","min_stack_count","max_event_age"}|set(RESEARCH_DEFAULTS)
        if not isinstance(variants,dict) or not variants or any(not isinstance(settings,dict) or set(settings)-allowed for settings in variants.values()):
            raise ValueError("invalid offline parameter keys")
        for settings in variants.values():
            research_settings({k:v for k,v in settings.items() if k in RESEARCH_DEFAULTS})
        return self._snapshot(parameter_variants=variants)

    def _snapshot(self,*,comparisons=False,parameter_variants=None):
        now=self.now
        base=self.engine.snapshot(now)
        result={"symbol":self.symbol,"observed_ts":now,"market":base,
                "decision":"WAIT","candidate":None,"probability":None}
        elapsed=0 if self.started is None else max(0,now-self.started)
        trades=list(self.engine.trades)
        result["readiness"]={
            "profile_warmup":self.started is not None and elapsed>=self.profile_seconds,
            "quote_fresh":bool(base["quote_fresh"]),
            "trade_coverage":bool(trades and len(trades)<self.engine.trades.maxlen and trades[0].ts<=now-self.profile_seconds+30),
            "elapsed_seconds":elapsed,
            "required_seconds":self.profile_seconds,
            "trade_count":len(trades),
            "bars_60":len(self.bars[60]),
            "bars_300":len(self.bars[300])}
        for interval,bars in self.bars.items():
            result["readiness"][f"bars_{interval}_contiguous"]=bool(bars) and all(
                b.ts-a.ts==interval for a,b in zip(bars,list(bars)[1:]))
            result["readiness"][f"bars_{interval}_fresh"]=bool(bars) and 0<=now-(bars[-1].ts+interval)<interval
            result["readiness"][f"bars_{interval}_contiguous_suffix_count"]=len(closed_suffix(bars,interval,now))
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
        args=dict(now=now,quote={"bid":self.engine.bid,"ask":self.engine.ask,"ts":self.engine.quote_ts},
                          regime=r,structure=s,flow=e["current"],evidence=e,auction=a,
                          liquidity=l,previous_regime=self.previous_regime,alignment=alignment(s,higher),**self.strategy_settings)
        decision=evaluate(**args)
        if comparisons:
            from research_policies import compare
            result["comparison_candidates"]=compare(higher_structure=higher,regime_bar_ts=self.last_regime_bar,**args)
        if parameter_variants is not None:
            from strategy import _evaluate
            parameter_candidates={}
            cached={tuple(RESEARCH_DEFAULTS.values()):e}
            for name,settings in parameter_variants.items():
                features=research_settings({k:v for k,v in settings.items() if k in RESEARCH_DEFAULTS})
                key=tuple(features[k] for k in RESEARCH_DEFAULTS)
                if key not in cached:
                    cached[key]=research_evidence(trades,now,self.tick,features)
                alt_e=cached[key]
                strategy_settings={k:v for k,v in settings.items() if k not in RESEARCH_DEFAULTS}
                alt=_evaluate(**dict(args,**strategy_settings,flow=alt_e["current"],evidence=alt_e))["candidate"]
                if alt is not None:
                    alt["observed_ts"]=now
                parameter_candidates[name]=alt
            result["parameter_candidates"]=parameter_candidates
        if decision["candidate"]:
            decision["candidate"]["observed_ts"]=now
        result["readiness"].update(regime_ready=r["regime"]!="unknown",structure_ready=bool(s.get("ready")),higher_structure_ready=bool(higher.get("ready")),evidence_ready=bool(e.get("ready")),liquidity_fresh=bool(l.get("fresh")))
        result.update(decision)
        result.update(regime=r,structure=s,auction=a,evidence=e,liquidity=l)
        return result
