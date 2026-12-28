"""User-defined London/overlap sweep, absorption, midpoint limit, partial exit.
Fixed research interpretation; no parameter selection, no live orders.
"""
import argparse,json,sys
from pathlib import Path
from collections import Counter
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from direct_audit.run import input_features
from v2.run import market_structure
from v3.run import metrics
from exit_analysis.run import load_prices,ctc_price
from delta_cost.reprice import FEE_BPS

SWEEP=2.;STOP=3.;TP1=5.;TP2=10.;PART=.7;WAIT=5;HOLD=60
def session(t):
    m=t.hour*60+t.minute
    if t.weekday()>=5:return ''
    if 420<=m<630:return 'london'
    if 780<=m<1020:return 'overlap'
    return ''

def levels(x):
    c=x.close
    # M15 bar close labels; a just-closed M15 candle is usable at M1 close.
    ema=c.resample('15min',label='right',closed='left').last().ewm(span=50,adjust=False,min_periods=50).mean()
    aligned=ema.reindex(x.index+pd.Timedelta(minutes=1),method='ffill').set_axis(x.index)
    day=x.index.normalize()
    asia=x[(x.index.hour<7)].groupby(x.index[x.index.hour<7].normalize()).agg({'high':'max','low':'min'})
    prev=x.groupby(day).agg({'high':'max','low':'min'});prev.index=prev.index+pd.Timedelta(days=1)
    st=market_structure(x)
    return pd.DataFrame(dict(ema=aligned,asia_hi=asia.high.reindex(day).to_numpy(),asia_lo=asia.low.reindex(day).to_numpy(),
        prev_hi=prev.high.reindex(day).to_numpy(),prev_lo=prev.low.reindex(day).to_numpy(),
        swing_hi=st.pivot_hi.shift(),swing_lo=st.pivot_lo.shift()),index=x.index)

def setups(x):
    """Observe sweep and next-bar delta, reclaim within 3 closed bars.
    Emit only at confirmation close, sorted by decision time. All limits
    activate following minute; distinct levels use Asia > prior day > pivot."""
    z=levels(x);o,h,l,c=(x[k].to_numpy() for k in ('open','high','low','close'))
    ratio=(x.taker_buy_volume/x.volume.replace(0,np.nan)).to_numpy()
    t=x.index; out=[];seen=set()
    for i in range(1,len(x)-3):
        label=session(t[i])
        if not label:continue
        for d,suffix in ((1,'lo'),(-1,'hi')):
            extreme=l[i] if d==1 else h[i]
            for family in ('asia','prev','swing'):
                lv=float(z[f'{family}_{suffix}'].iloc[i])
                if not np.isfinite(lv) or d*(c[i-1]-lv)<0 or d*(lv-extreme)<SWEEP:continue
                # Flip on sweep candle or directional taker impulse on next.
                r0=ratio[i] if d==1 else 1-ratio[i]
                rp=ratio[i-1] if d==1 else 1-ratio[i-1]
                rn=ratio[i+1] if d==1 else 1-ratio[i+1]
                flow=i if r0>.5 and rp<=.5 else i+1 if rn>.58 else None
                if flow is None:continue
                reclaim=next((j for j in range(i,i+3) if d*(c[j]-lv)>0),None)
                if reclaim is None:continue
                j=max(flow,reclaim)
                if session(t[j])!=label or t[j].normalize()!=t[i].normalize():continue
                if d*(c[j]-lv)<=0 or d*(c[j]-z.ema.iloc[j])<=0 or not np.isfinite(z.ema.iloc[j]):continue
                if not session(t[j+1])==label:continue
                if (j,d) in seen:break
                # Native tick is 0.01; round midpoint away from market for limit.
                midpoint=(h[i]+l[i])/2
                limit=round((np.floor(midpoint*100+1e-8) if d==1 else np.ceil(midpoint*100-1e-8))/100,2)
                if d*(c[j]-limit)<=0:continue # avoid a marketable limit
                seen.add((j,d))
                out.append(dict(sweep=i,signal=j,side=d,limit=limit,level=lv,level_type=family,session=label,
                    sweep_depth=d*(lv-extreme),flow_type='flip' if flow==i else 'next_impulse'))
                break
    return sorted(out,key=lambda r:(r['signal'],r['sweep'],-r['side']))

def play(x,p,tape,bps=FEE_BPS):
    """Trade-through limit proxy; exact timestamp order at raw print granularity.
    70% at +5, remainder at +10 or fee-aware CTC, max hold 60 minutes.
    Stops use first crossing print; targets use predeclared limit price."""
    t=x.index; j=p['signal'];d=p['side'];entry=p['limit'];e=None;pos=None
    end=j
    for k in range(j+1,min(j+WAIT+1,len(t))):
        if session(t[k])!=p['session'] or t[k].normalize()!=t[j].normalize():break
        end=k
        hits=np.flatnonzero(d*(tape[k]-entry)<-1e-8)
        if len(hits):e=k;pos=int(hits[0]);break
    if e is None:return None,end
    last=min(e+HOLD-1,len(t)-1)
    stop=-STOP; first=False;legs=[];remain=1.
    ctc=d*(ctc_price(entry,d,bps)-entry)
    for k in range(e,last+1):
        moves=d*(tape[k]-entry);cursor=pos if k==e else 0
        while cursor<len(moves) and remain>1e-9:
            target=TP2 if first else TP1
            hits=np.flatnonzero((moves[cursor:]<=stop+1e-8)|(moves[cursor:]>=target-1e-8))
            if not len(hits):break
            ix=cursor+int(hits[0]);m=float(moves[ix])
            if m<=stop+1e-8:
                legs.append((remain,m,'ctc' if first else 'stop'));remain=0.;break
            if not first:
                legs.append((PART,TP1,'tp1'));remain-=PART;first=True;stop=ctc
            else:
                legs.append((remain,TP2,'tp2'));remain=0.;break
            cursor=ix+1
        if remain<=1e-9:break
        if k==last:
            legs.append((remain,float(moves[-1]),'timeout'));remain=0.;break
    gross=sum(q*m for q,m,_ in legs)
    return dict(entry_index=e,exit_index=k,entry_time=t[e].isoformat(),exit_minute=t[k].isoformat(),
        side=d,entry=entry,exit=entry+d*gross,risk=STOP,initial_stop=entry-d*STOP,tp1=first,
        tp2=any(reason=='tp2' for _,_,reason in legs),reason=legs[-1][-1],ambiguous=False,
        session=p['session'],level_type=p['level_type'],sweep_depth=p['sweep_depth'],flow_type=p['flow_type'],
        sweep_time=t[p['sweep']].isoformat(),signal_time=t[j].isoformat(),legs=json.dumps(legs)),k

def replay(x,ps,tape):
    rows=[];busy=-1;counts=Counter()
    for p in ps:
        if p['signal']<busy:counts['blocked']+=1;continue
        q,busy=play(x,p,tape)
        if q is None:counts['unfilled']+=1
        else:rows.append(q);counts['filled']+=1
    return pd.DataFrame(rows),dict(counts)

def audit(root,month,out):
    x=input_features(root,month);ps=setups(x)
    needed={k for p in ps for k in range(p['signal']+1,min(len(x),p['signal']+WAIT+HOLD))}
    print(month,'setups',len(ps),'required minutes',len(needed),flush=True)
    tape,meta=load_prices(root,x,needed);t,counts=replay(x,ps,tape)
    t.to_csv(out/f'{month}_trades.csv',index=False)
    pd.DataFrame(ps).to_csv(out/f'{month}_setups.csv',index=False)
    def scores(z):return {str(b):metrics(z,b) for b in (0,FEE_BPS,1.5,2.)}
    groups={}
    if len(t):
        for col in ('session','side','level_type','flow_type'):
            groups[col]={str(key):scores(z) for key,z in t.groupby(col)}
    result=dict(month=month,setup_count=len(ps),dispositions=counts,raw_coverage=meta,results=scores(t),groups=groups,
        locked=dict(sweep_points=SWEEP,reclaim_bars=3,stop=STOP,tp1=TP1,tp2=TP2,partial=PART,limit_timeout=WAIT,max_hold=HOLD),
        limitations=['M1 sweep only, midpoint limit only, fixed stops/targets; no FVG, M5 ATR or discretionary trend exception in this first trial.',
        'CVD proxy via taker delta flip or following bar ratio >58% (mirrored for shorts); not order book absorption.',
        'Trade-through limit proxy; no queue, spread, latency, impact or funding; fee-aware CTC fixed at 1.18 bps even stress accounting.',
        'Both months already inspected for other strategies; descriptive new-strategy results, not independent validation.'],
        promotion_allowed=False)
    (out/f'{month}_summary.json').write_text(json.dumps(result,indent=2))
    print(month,json.dumps(dict(counts=counts,raw=meta,results=result['results'])),flush=True)

def main():
    p=argparse.ArgumentParser();p.add_argument('--data',type=Path,required=True);p.add_argument('--month',choices=['2026-10','2026-11'],required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True);audit(a.data,a.month,a.out)
if __name__=='__main__':main()
