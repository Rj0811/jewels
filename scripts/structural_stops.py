import pandas as pd

def structural_signals(minute, history, tf=1, buffer_atr=0.0):
    """Use completed, contiguous candles and two confirmed right-hand bars."""
    bars = history[["open","high","low","close"]].resample(f"{tf}min", closed="right", label="right").agg({"open":"first","high":"max","low":"min","close":"last"})
    counts = history.close.resample(f"{tf}min", closed="right", label="right").count()
    bars = bars.loc[counts.eq(tf)].dropna()
    h,l = bars.high,bars.low
    contiguous = bars.index.to_series().diff().eq(pd.Timedelta(minutes=tf)).rolling(4).sum().eq(4)
    high = h.shift(2).where(contiguous & (h.shift(2)>h.shift(4)) & (h.shift(2)>h.shift(3)) & (h.shift(2)>h.shift(1)) & (h.shift(2)>h))
    low = l.shift(2).where(contiguous & (l.shift(2)<l.shift(4)) & (l.shift(2)<l.shift(3)) & (l.shift(2)<l.shift(1)) & (l.shift(2)<l))
    tr = pd.concat([h-l,(h-bars.close.shift()).abs(),(l-bars.close.shift()).abs()],axis=1).max(axis=1)
    atr = tr.rolling(14,min_periods=14).mean()
    levels = pd.DataFrame({"high":high.ffill(),"low":low.ffill(),"atr":atr}).reindex(minute.index,method="ffill")
    out = minute.copy()
    out['trail_long'] = levels.low - (levels.atr*buffer_atr if buffer_atr else 0.0)
    out['trail_short'] = levels.high + (levels.atr*buffer_atr if buffer_atr else 0.0)
    buy = out.signal.eq("BUY")
    sell = out.signal.eq("SELL")
    pad = levels.atr*buffer_atr if buffer_atr else 0.0
    stop = (levels.low-pad).where(buy,levels.high+pad)
    valid = (buy & stop.lt(out.close)) | (sell & stop.gt(out.close))
    out.loc[valid,"stop_loss"] = stop[valid]
    out.loc[valid,"take_profit"] = out.close[valid]+(out.close[valid]-stop[valid])*2
    out.loc[(buy|sell)&~valid,"signal"] = "HOLD"
    return out
