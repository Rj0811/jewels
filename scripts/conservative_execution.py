import pandas as pd

def execute(signals, cost_bps=1.0, exit_profile='legacy'):
    if exit_profile not in ('legacy', 'one_r_be', 'one_r_trail', 'one_r_structure'):
        raise ValueError(exit_profile)
    trades = []
    pos = None
    pending = None
    cost = cost_bps / 10000
    for t, b in signals.iterrows():
        o,h,l,c = (float(b[k]) for k in ("open","high","low","close"))
        if pos is None and pending is not None:
            side,sl,tp,signal_time = pending
            entry = o * (1 + side*cost)
            risk = side*(entry-sl)
            if risk > 0 and side*(tp-entry)>0:
                pos = dict(side=side,entry=entry,sl=sl,tp=tp if exit_profile == "legacy" else entry+side*2*risk,trail=entry,risk=risk,entry_time=t,signal_time=signal_time,partial=False,realized=0.0)
        pending = None
        if pos is not None:
            s,e,r = pos["side"],pos["entry"],pos["risk"]
            stop = pos["trail"] if pos["partial"] else pos["sl"]
            target = pos["tp"]
            milestone = e+s*(2 if exit_profile == "legacy" else 1)*r
            def hit(price, favorable):
                return (h>=price if s==1 else l<=price) if favorable else (l<=price if s==1 else h>=price)
            def rr(price):
                return s*(price*(1-s*cost)-e)/r
            exit_price = None
            reason = None
            if hit(stop,False):
                exit_price = min(o,stop) if s==1 else max(o,stop)
                reason = "STOP"
            elif exit_profile != "legacy" and not pos["partial"] and hit(milestone,True):
                pos["partial"] = True
                pos["realized"] = 0.5*rr(milestone)
                if hit(e,False):
                    exit_price=e
                    reason="PARTIAL_BE"
                elif hit(target,True):
                    exit_price=target
                    reason="TARGET"
            elif hit(target,True):
                if not pos["partial"] and s*(target-milestone)>=0:
                    pos["partial"]=True
                    pos["realized"]=0.5*rr(milestone)
                exit_price=target
                reason="TARGET"
            elif not pos["partial"] and s*(target-milestone)>0 and hit(milestone,True):
                pos["partial"]=True
                pos["realized"]=0.5*rr(milestone)
                if hit(e,False):
                    exit_price=e
                    reason="PARTIAL_BE"
            # Ratchet only for the next bar; do not assume intrabar ordering.
            if exit_profile == "one_r_trail" and pos["partial"] and hit(e+s*1.5*r,True):
                pos["trail"] = e+s*0.5*r
            if exit_profile == "one_r_structure" and pos["partial"]:
                candidate = b.get("trail_long" if s == 1 else "trail_short", float("nan"))
                if pd.notna(candidate) and s*(candidate-pos["trail"]) > 0 and s*(c-candidate)>0 and s*(target-candidate)>0:
                    pos["trail"] = float(candidate)
            if exit_price is not None:
                trades.append(dict(pos,exit_time=t,exit_price=exit_price,exit_reason=reason,r_multiple=pos["realized"]+(0.5 if pos["partial"] else 1)*rr(exit_price)))
                pos=None
        if pos is None and b["signal"] in ("BUY","SELL"):
            pending=(1 if b["signal"]=="BUY" else -1,float(b["stop_loss"]),float(b["take_profit"]),t)
    if pos is not None:
        s=pos["side"]
        r=s*(c*(1-s*cost)-pos["entry"])/pos["risk"]
        trades.append(dict(pos,exit_time=t,exit_price=c,exit_reason="DATA_END",r_multiple=pos["realized"]+(0.5 if pos["partial"] else 1)*r))
    return pd.DataFrame(trades)

def summarize(trades):
    r=trades.get("r_multiple",pd.Series(dtype=float))
    wins=r[r>0]; losses=r[r<0]
    equity=pd.concat([pd.Series([0.0]),r.reset_index(drop=True)]).cumsum()
    return dict(trades=len(r),win_rate=float((r>0).mean()*100) if len(r) else 0,net_r=float(r.sum()),profit_factor=float(wins.sum()/-losses.sum()) if len(losses) else None,expectancy=float(r.mean()) if len(r) else 0,max_drawdown_r=float((equity.cummax()-equity).max()))
