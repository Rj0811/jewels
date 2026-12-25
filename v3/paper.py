"""Persistent paper execution. No exchange order endpoints."""
import math
from decimal import Decimal
from datetime import datetime, timezone
from risk import assess, Limits
from costs import estimate_linear_cost
from fills import simulate_fill

def recover_paper_state(events):
    """Pure ledger recovery used by the paper engine and read-only dashboard."""
    position=None
    closed=[]
    used=set()
    for e in events:
        p=e["payload"]
        if e["kind"]=="paper_entry":
            if position: raise ValueError("overlapping journal positions")
            position=p
            used.add(p["candidate_id"])
        elif e["kind"]=="paper_exit_pending":
            if not position or p["candidate_id"]!=position["candidate_id"]:
                raise ValueError("unmatched pending exit")
            position=dict(position,pending_exit=p["reason"],exit_ready_ts=p.get("exit_ready_ts",e["observed_ts"]))
        elif e["kind"]=="paper_partial_exit":
            if not position or p["candidate_id"]!=position["candidate_id"]:
                raise ValueError("unmatched partial exit")
            position=dict(position,remaining=p["remaining"],exit_legs=p["exit_legs"],last_fill_ts=p["last_fill_ts"])
        elif e["kind"]=="paper_management":
            if not position or p["candidate_id"]!=position["candidate_id"] or "management" not in position:
                raise ValueError("unmatched management state")
            sign=1 if position["side"]=="BUY" else -1
            state=p["management"]
            if (state["policy_id"]!=position["management"]["policy_id"]
                    or not math.isfinite(p["stop"]) or sign*(p["stop"]-position["stop"])<0
                    or not math.isfinite(state["last_quote_ts"])
                    or state["last_quote_ts"]<=position["management"]["last_quote_ts"]
                    or any(not math.isfinite(state[k]) or state[k]<position["management"][k] for k in ("mfe_points","mae_points"))
                    or (position.get("pending_exit") and state.get("terminal_reason")!=position["pending_exit"])):
                raise ValueError("invalid management progression")
            remaining=Decimal(p["remaining"])
            legs=p["exit_legs"]
            previous=position.get("exit_legs",[])
            if (not 0<remaining<=Decimal(str(position.get("remaining",position["quantity"])))
                    or legs[:len(previous)]!=previous
                    or any(Decimal(l["quantity"])<=0 for l in legs)
                    or sum((Decimal(l["quantity"]) for l in legs),Decimal(0))+remaining!=Decimal(str(position["quantity"]))):
                raise ValueError("invalid managed quantity progression")
            position=dict(position,management=state,stop=p["stop"],remaining=p["remaining"],
                          exit_legs=legs,last_fill_ts=p["last_fill_ts"])
            if state.get("terminal_reason"):
                if state["terminal_reason"] not in ("stop","target","timeout") or (position.get("pending_exit") and position["pending_exit"]!=state["terminal_reason"]):
                    raise ValueError("invalid managed terminal intent")
                position.update(pending_exit=state["terminal_reason"],exit_ready_ts=state["terminal_ready_ts"])
        elif e["kind"]=="paper_exit":
            if not position or p["candidate_id"]!=position["candidate_id"]:
                raise ValueError("unmatched journal exit")
            closed.append(p)
            position=None
    return position,closed,used

class Paper:
    def __init__(self,journal,symbol,*,equity,point_value,quantity_step,min_quantity,max_quantity,cost_per_unit,limits=Limits(),linear_fee_rate=None,slippage_points=0,exit_latency_seconds=0.25):
        self.j=journal
        self.symbol=symbol
        self.initial=equity
        self.spec=dict(point_value=point_value,quantity_step=quantity_step,min_quantity=min_quantity,max_quantity=max_quantity,cost_per_unit=cost_per_unit)
        self.limits=limits
        self.linear_fee_rate=linear_fee_rate
        self.slippage_points=slippage_points
        if not math.isfinite(exit_latency_seconds) or exit_latency_seconds<0:
            raise ValueError('invalid exit latency')
        self.exit_latency_seconds=exit_latency_seconds
        if linear_fee_rate is not None:
            estimate_linear_cost(entry=1,exit=1,point_value=point_value,taker_rate=linear_fee_rate,slippage_points=slippage_points)
        self.position,self.closed,self.used=recover_paper_state(journal.replay(symbol,kinds=("paper_entry","paper_exit_pending","paper_partial_exit","paper_management","paper_exit")))
        if type(self) is Paper and any("management" in p for p in self.closed+([self.position] if self.position else [])):
            raise ValueError("managed experiment ledger cannot be opened in ordinary paper mode")
    def _entry_extras(self,p):
        return {}
    @staticmethod
    def day(ts):
        return datetime.fromtimestamp(ts,timezone.utc).date()
    def quote(self,quote,now,book=None):
        bid,ask,ts=(quote[k] for k in ("bid","ask","ts"))
        if not all(math.isfinite(x) for x in (bid,ask,ts,now)) or not 0<bid<=ask or not 0<=now-ts<=5:
            return None
        p=self.position
        if not p or ts<=max(p["ts"],p.get("last_fill_ts",0)):
            return None
        sign=1 if p["side"]=="BUY" else -1
        price=bid if sign==1 else ask
        reason=("stop" if sign*(price-p["stop"])<=0 else "target" if sign*(price-p["target"])>=0 else "timeout" if now-p["ts"]>=3600 else None)
        reason=p.get("pending_exit") or reason
        if reason is None:
            return None
        if not p.get("pending_exit"):
            ready=now+self.exit_latency_seconds if p.get("depth_required") else now
            self.j.append(self.symbol,"paper_exit_pending",ts,{"candidate_id":p["candidate_id"],"reason":reason,"exit_ready_ts":ready},observed_ts=now,source_id=p["candidate_id"])
            p=dict(p,pending_exit=reason,exit_ready_ts=ready)
            self.position=p
        if ts<p.get("exit_ready_ts",0):
            return None
        fill=None
        remaining=Decimal(str(p.get("remaining",p["quantity"])))
        filled=remaining
        if p.get("depth_required"):
            if book is None:
                return None
            fill=simulate_fill("SELL" if sign==1 else "BUY",remaining,book["buy"],book["sell"])
            filled=Decimal(fill["filled"])
            if filled<=0:
                return None
            price=float(fill["average_price"])
        gross=sign*(price-p["entry"])
        actual_cost=p["cost_per_unit"]
        if p.get("linear_fee_rate") is not None:
            actual_cost=float(estimate_linear_cost(entry=p["entry"],exit=price,point_value=p["point_value"],taker_rate=p["linear_fee_rate"],slippage_points=p["slippage_points"])["cost_per_unit"])
        net_points=gross-actual_cost/p["point_value"]
        legs=list(p.get("exit_legs",[]))
        legs.append(dict(quantity=str(filled),price=price,cost_per_unit=actual_cost,ts=now,fill=fill))
        remaining-=filled
        if remaining>0:
            state=dict(candidate_id=p["candidate_id"],remaining=str(remaining),exit_legs=legs,last_fill_ts=ts)
            self.j.append(self.symbol,"paper_partial_exit",ts,state,observed_ts=now,source_id=f'{p["candidate_id"]}:{ts}')
            self.position=dict(p,**state)
            return None
        total=float(p["quantity"])
        price=sum(float(l["quantity"])*l["price"] for l in legs)/total
        actual_cost=sum(float(l["quantity"])*l["cost_per_unit"] for l in legs)/total
        gross=sign*(price-p["entry"])
        net_points=gross-actual_cost/p["point_value"]
        result=dict(p,remaining="0",exit_legs=legs,exit_fill=fill,exit=price,exit_ts=now,reason=reason,gross_points=gross,
                    realized_cost_per_unit=actual_cost,net_points=net_points,net=net_points*p["point_value"]*total)
        self.j.append(self.symbol,"paper_exit",ts,result,observed_ts=now,source_id=p["candidate_id"])
        self.closed.append(result)
        self.position=None
        return result
    def consider(self,candidate,quote,now,book=None):
        if not candidate:
            return {"allowed":False,"reason":"no candidate"}
        ident=f'{candidate["model"]}:{candidate["side"]}:{candidate["trigger_ts"]}'
        if ident in self.used:
            return {"allowed":False,"reason":"duplicate setup"}
        if not 0<=now-candidate["observed_ts"]<=5:
            return {"allowed":False,"reason":"stale candidate"}
        today=self.day(now)
        daily=[p for p in self.closed if self.day(p["exit_ts"])==today]
        equity=self.initial+sum(p["net"] for p in self.closed)
        streak=0
        for p in reversed(daily):
            if p["net"]>=0: break
            streak+=1
        entries=sum(self.day(p["ts"])==today for p in self.closed)
        spec=dict(self.spec)
        if self.linear_fee_rate is not None:
            try:
                entry=quote["ask"] if candidate["side"]=="BUY" else quote["bid"]
                worst_exit=max(candidate["target_reference"],candidate["stop_reference"])
                spec["cost_per_unit"]=max(spec["cost_per_unit"],float(estimate_linear_cost(entry=entry,exit=worst_exit,point_value=spec["point_value"],taker_rate=self.linear_fee_rate,slippage_points=self.slippage_points)["cost_per_unit"]))
            except (KeyError,TypeError,ValueError,ArithmeticError):
                return {"allowed":False,"reason":"invalid dynamic cost estimate"}
        decision=assess(candidate=candidate,quote=quote,now=now,equity=equity,
                        day_start_equity=equity-sum(p["net"] for p in daily),
                        realized_net=sum(p["net"] for p in daily),
                        realized_points=sum(p["net_points"] for p in daily),
                        trades_today=entries,consecutive_losses=streak,
                        last_exit_ts=self.closed[-1]["exit_ts"] if self.closed else None,
                        open_position=self.position is not None,limits=self.limits,**spec)
        fill=None
        if decision["allowed"] and book is not None:
            fill=simulate_fill(candidate["side"],decision["quantity"],book["buy"],book["sell"])
            # Conservative first integration: reject entries requiring price walking.
            if not fill["complete"] or float(fill["average_price"])!=decision["entry_reference"]:
                decision=dict(decision,allowed=False,quantity=0,reason="insufficient liquidity at risk-approved entry")
        self.j.append(self.symbol,"risk",quote["ts"],dict(decision,candidate_id=ident),observed_ts=now)
        if not decision["allowed"]:
            return decision
        p=dict(depth_required=book is not None,entry_fill=fill,candidate_id=ident,side=candidate["side"],entry=decision["entry_reference"],
               stop=candidate["stop_reference"],target=candidate["target_reference"],
               quantity=decision["quantity"],ts=now,point_value=self.spec["point_value"],
               cost_per_unit=spec["cost_per_unit"],linear_fee_rate=self.linear_fee_rate,slippage_points=self.slippage_points)
        p.update(self._entry_extras(p))
        if "entry_queued_ts" in candidate and "entry_ready_ts" in candidate:
            p.update(entry_queued_ts=candidate["entry_queued_ts"],entry_ready_ts=candidate["entry_ready_ts"],
                     candidate_observed_ts=candidate["observed_ts"])
        self.j.append(self.symbol,"paper_entry",quote["ts"],p,observed_ts=now,source_id=ident)
        self.position=p
        self.used.add(ident)
        return decision
