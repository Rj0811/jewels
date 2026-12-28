"""Frozen V3 confirmed-pullback experiment and causal research replay export."""
import argparse,json,sys
from collections import Counter
from pathlib import Path
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from direct_audit.run import input_features,stats
from discover import FOLDS
from v2.run import market_structure
from session_sweep.run import session,levels
from exit_analysis.run import load_prices,ctc_price
from delta_cost.reprice import FEE_BPS
from v2_transfer.run import raw_trade

MONTHS=('2026-07','2026-08','2026-09','2026-10','2026-11')
SWEEP_DEPTH=.1; DISPLACEMENT=.8; BREAK_WAIT=15; PULL_WAIT=10; MAX_DISTANCE=5.; HOLD=60

def known_levels(x):
    z=levels(x)
    # Asian levels only become available when its session ends at 07:00 UTC.
    z.loc[x.index.hour<7,['asia_hi','asia_lo']]=np.nan
    hour=x[['high','low']].resample('1h',label='right',closed='left').agg({'high':'max','low':'min'})
    h=hour.reindex(x.index+pd.Timedelta(minutes=1),method='ffill').set_axis(x.index)
    z['hour_hi']=h.high;z['hour_lo']=h.low
    return z

def event(i,kind,setup,price=None,**kw):
    return dict(i=int(i),kind=kind,id=setup['id'],side=int(setup['side']),price=None if price is None else float(price),**kw)

def setups(x,z,start,end,flow_gate=True):
    """Observe sweep, later structure break, later pullback rejection, next open.
    All decision events reveal only at close of the respective candle. Entry
    eligibility at next open; no outcome used in signal generation."""
    start,end=pd.Timestamp(start,tz='UTC'),pd.Timestamp(end,tz='UTC')
    t=x.index;o,h,l,c=(x[k].to_numpy() for k in ('open','high','low','close'))
    atr=x.atr.shift().to_numpy();flow=x.flow.to_numpy()
    hi5=x.high.shift().rolling(5).max().to_numpy();lo5=x.low.shift().rolling(5).min().to_numpy()
    cols={k:z[k].to_numpy() for k in ('asia_hi','asia_lo','prev_hi','prev_lo','hour_hi','hour_lo','swing_hi','swing_lo')}
    active={1:None,-1:None};events=[];plans=[]
    for i in range(1,len(x)-1):
        if t[i]<start or t[i]>=end:continue
        ses=session(t[i])
        for d,suffix in ((1,'lo'),(-1,'hi')):
            s=active[d];ext=l[i] if d==1 else h[i]
            if s:
                age=i-(s['break_i'] if s['stage']=='pullback' else s['sweep_i'])
                expired=age>(PULL_WAIT if s['stage']=='pullback' else BREAK_WAIT)
                if not ses or s['session']!=ses or t[i].date()!=t[s['sweep_i']].date() or expired or d*(ext-s['anchor'])<0:
                    events.append(event(i,'cancel',s,s['anchor'],reason='anchor breached' if d*(ext-s['anchor'])<0 else 'expired or session ended'))
                    active[d]=None;s=None
            if s and s['stage']=='break':
                pivot=cols['swing_hi' if d==1 else 'swing_lo'][i];local=hi5[i] if d==1 else lo5[i]
                if i>s['sweep_i'] and np.isfinite(atr[i]) and atr[i]>0 and d*(c[i]-o[i])>DISPLACEMENT*atr[i] and d*(c[i]-pivot)>0 and d*(c[i]-local)>0:
                    s.update(stage='pullback',break_i=i,mid=float((o[i]+c[i])/2),pivot=float(pivot))
                    events.append(event(i,'structure',s,pivot,mid=s['mid'],anchor=s['anchor'],level=s['level']))
                    continue
            if s and s['stage']=='pullback' and i>s['break_i']:
                if d*(ext-s['mid'])<=0 and d*(c[i]-s['mid'])>0 and d*(c[i]-o[i])>0:
                    ratio=(1+d*flow[i])/2
                    if flow_gate and (not np.isfinite(ratio) or not .5<=ratio<=.58+1e-12):
                        events.append(event(i,'flow_reject',s,s['mid'],ratio=float(ratio) if np.isfinite(ratio) else None))
                        continue
                    e=i+1;last=e+HOLD-1
                    events.append(event(i,'confirm',s,s['mid'],ratio=float(ratio) if np.isfinite(ratio) else None,anchor=s['anchor']))
                    if last>=len(t) or t[last]>=end or session(t[e])!=ses or t[last].weekday()>=5:
                        events.append(event(i,'cancel',s,s['mid'],reason='horizon or session boundary'))
                    elif not 0<d*(o[e]-s['anchor'])<=MAX_DISTANCE:
                        events.append(event(e,'cancel',s,float(o[e]),reason='next open outside anchor zone'))
                    else:
                        plans.append(dict(**s,signal=i,e=e,last=last,entry=float(o[e]),ratio=float(ratio) if np.isfinite(ratio) else None))
                    active[d]=None
                    continue
            if s or not ses:continue
            # Prev day > Asia > completed H1, deterministic single setup per side.
            for name in ('prev','asia','hour'):
                lv=cols[f'{name}_{suffix}'][i]
                if np.isfinite(lv) and d*(c[i-1]-lv)>=0 and d*(lv-ext)>=SWEEP_DEPTH and d*(c[i]-lv)>0:
                    s=dict(id=f'{i}:{d}',side=d,stage='break',sweep_i=i,level=float(lv),anchor=float(ext),level_type=name,session=ses)
                    active[d]=s
                    events.append(event(i,'sweep',s,lv,anchor=s['anchor'],level_type=name))
                    break
    return sorted(plans,key=lambda p:(p['e'],-p['side'])),events

def trade_events(x,tape,p):
    """Use frozen raw exit engine, independently trace first TP1 time for UI."""
    e,last,d,entry=(p[k] for k in ('e','last','side','entry'))
    if abs(tape[e][0]-entry)>1e-7:raise ValueError('raw open mismatch')
    q=raw_trade(x,tape,e,last,d,entry,partial=True)
    ev=[event(e,'entry',p,entry,stop=entry-d*5,tp1=entry+d*5,tp2=entry+d*10,anchor=p['anchor'],level=p['level'],mid=p['mid'])]
    if q['tp1']:
        for k in range(e,q['exit_index']+1):
            a=d*(tape[k]-entry)
            if np.any(a>=5-1e-8):
                ev.append(event(k,'tp1',p,entry+d*5,ctc=ctc_price(entry,d,FEE_BPS)));break
        else:raise ValueError('TP1 trace missing')
    legs=json.loads(q['legs']);last_move=legs[-1][1]
    net=d*(q['exit']-entry)-FEE_BPS*(entry+q['exit'])/10000
    ev.append(event(q['exit_index'],'exit',p,entry+d*last_move,reason=q['reason'],net=float(net)))
    q.update(setup_id=p['id'],signal_index=p['signal'],sweep_index=p['sweep_i'],structure_index=p['break_i'],
             level=p['level'],anchor=p['anchor'],mid=p['mid'],level_type=p['level_type'],ratio=p['ratio'])
    return q,ev

def replay(x,tape,plans,events):
    busy=-1;rows=[];ev=list(events)
    for p in plans:
        if p['e']<=busy:
            ev.append(event(p['e'],'blocked',p,p['entry'],reason='position already open'));continue
        q,v=trade_events(x,tape,p);rows.append(q);ev.extend(v);busy=q['exit_index']
    return pd.DataFrame(rows),sorted(ev,key=lambda v:v['i'])

def export(x,z,month,variants,out):
    # compact arrays; each event index refers to an M1 bar. UI masks unrevealed rows.
    # Candle timestamp is bar open; replay time is bar close.
    def safe(arr):return [[None if pd.isna(v) else round(float(v),5) for v in row] for row in arr]
    bundle=dict(schema=1,symbol='XAUUSDT',month=month,source='Binance USD-M futures raw trades + 1m klines',
        start=int(x.index[0].timestamp()),interval=60,
        candles=safe(x[['open','high','low','close','volume','flow']].to_numpy()),
        level_names=['PDH','PDL','Asia H','Asia L','H1 H','H1 L'],
        levels=safe(z[['prev_hi','prev_lo','asia_hi','asia_lo','hour_hi','hour_lo']].to_numpy()),
        variants=variants)
    path=out/f'{month}.json';path.write_text(json.dumps(bundle,separators=(',',':'),allow_nan=False))
    return path

def audit(root,month,out):
    x=input_features(root,month);z=known_levels(x)
    folds=FOLDS if month=='2026-11' else {'full_month':(month+'-01',(pd.Timestamp(month+'-01')+pd.offsets.MonthBegin(1)).strftime('%Y-%m-%d'))}
    names={'confirmed_flow':True,'confirmed_no_flow':False}
    jobs={n:{f:setups(x,z,*bounds,flow_gate=v) for f,bounds in folds.items()} for n,v in names.items()}
    needed={k for fs in jobs.values() for plans,_ in fs.values() for p in plans for k in range(p['e'],p['last']+1)}
    tape,coverage=load_prices(root,x,needed)
    summary=dict(month=month,coverage=coverage,promotion_allowed=False,variants={});variants={}
    for n,fs in jobs.items():
        rows=[];events=[]
        for f,(plans,ev) in fs.items():
            t,v=replay(x,tape,plans,ev);rows.append(t);events.extend(v)
        allrows=pd.concat(rows,ignore_index=True);allrows.to_csv(out/f'{month}_{n}.csv',index=False)
        events=sorted(events,key=lambda e:e['i'])
        variants[n]=dict(events=events)
        summary['variants'][n]=dict(**stats(allrows),events=dict(Counter(e['kind'] for e in events)))
    (out/f'{month}_summary.json').write_text(json.dumps(summary,indent=2,allow_nan=False))
    export(x,z,month,variants,out)
    print(month,json.dumps(summary),flush=True)
    return summary

def main():
    p=argparse.ArgumentParser();p.add_argument('--data',type=Path,required=True);p.add_argument('--month',choices=MONTHS,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True);audit(a.data,a.month,a.out)
if __name__=='__main__':main()
