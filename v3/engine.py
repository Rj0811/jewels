"""Independent paper-only market engine. All prices in quote currency."""
from dataclasses import dataclass
from collections import deque
import math

@dataclass(frozen=True)
class Trade:
    ts: float
    price: float
    size: float
    side: str

class Engine:
    def __init__(self, target=10.0, stop=5.0, horizon=3600, max_spread=1.0):
        self.target, self.stop, self.horizon, self.max_spread = target, stop, horizon, max_spread
        self.trades = deque(maxlen=100000)
        self.bid = self.ask = self.quote_ts = None
        self.position = None
        self.closed = deque(maxlen=1000)
        self.last_signal_ts = 0
        self.reason = "warming up"

    def reset_feed(self):
        self.trades.clear()
        self.bid = self.ask = self.quote_ts = None
        self.reason = "feed disconnected; execution suspended"

    def quote(self, ts, bid, ask):
        if not all(math.isfinite(x) for x in (ts,bid,ask)) or not 0 < bid <= ask:
            raise ValueError("invalid quote")
        if self.quote_ts is not None and ts < self.quote_ts:
            return
        self.bid, self.ask, self.quote_ts = bid, ask, ts
        if self.position:
            p = self.position
            exit_price = bid if p["side"] == "BUY" else ask
            pnl = (exit_price-p["entry"]) * (1 if p["side"]=="BUY" else -1)
            if pnl >= self.target or pnl <= -self.stop or ts-p["ts"] >= self.horizon:
                self.closed.append(dict(p, exit=exit_price, exit_ts=ts, gross_points=pnl,
                    reason="target" if pnl>=self.target else "stop" if pnl<=-self.stop else "timeout"))
                self.position = None
                self.last_signal_ts = ts

    def trade(self, t):
        if t.side not in ("buy","sell") or not all(math.isfinite(x) and x>0 for x in (t.ts,t.price,t.size)):
            raise ValueError("invalid trade")
        if self.trades and t.ts < self.trades[-1].ts:
            return
        self.trades.append(t)
        while self.trades and self.trades[0].ts < t.ts-900:
            self.trades.popleft()

    def snapshot(self, now):
        recent = [t for t in self.trades if now-60 <= t.ts <= now]
        levels = {}
        for t in recent:
            level = levels.setdefault(str(t.price), {"buy":0.0,"sell":0.0})
            level[t.side] += t.size
        buy = sum(t.size for t in recent if t.side=="buy")
        sell = sum(t.size for t in recent if t.side=="sell")
        fresh = self.quote_ts is not None and 0 <= now-self.quote_ts <= 5
        return {"bid":self.bid,"ask":self.ask,"quote_fresh":fresh,"delta_60s":buy-sell,
                "footprint_60s":levels,"trade_count":len(recent),"position":self.position,
                "closed":list(self.closed),"decision":"WAIT","reason":self.reason,
                "probability":None,"mode":"paper","strategy_enabled":False}

    def paper_entry(self, side, now):
        # Explicit research entry only; no exchange orders and no automatic strategy.
        if side not in ("BUY","SELL") or self.position or self.quote_ts is None:
            raise ValueError("entry unavailable")
        if not 0 <= now-self.quote_ts <= 5 or self.ask-self.bid > self.max_spread:
            raise ValueError("stale or wide quote")
        self.position = {"side":side,"entry":self.ask if side=="BUY" else self.bid,"ts":now}
        return self.position
