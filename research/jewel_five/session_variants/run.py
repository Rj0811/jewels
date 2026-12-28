"""One-factor-at-a-time alternatives for user's London sweep strategy."""
import argparse,json,sys
from pathlib import Path
from collections import Counter
from dataclasses import dataclass,asdict
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from direct_audit.run import input_features
from v2.run import market_structure
from v3.run import metrics
from exit_analysis.run import load_prices,ctc_price
from delta_cost.reprice import FEE_BPS
from session_sweep.run import session,levels,setups as original_setups,WAIT,HOLD,TP1,PART

@dataclass(frozen=True)
class Variant:
    name:str
    tf:int=1
    depth:float=2.
    entry:str='midpoint'
    stop:str='fixed'
    target:str='fixed'

VARIANTS=[Variant('control'),Variant('m5_sweep',tf=5),Variant('fvg_entry',entry='fvg'),
    Variant('atr_stop',stop='atr'),Variant('one_point_sweep',depth=1.),Variant('structure_vwap_target',target='structure')]

def features(x):
    z=levels(x)
    m5=x.resample('5min',label='left',closed='left').agg({'open':'first','high':'max','low':'min','close':'last','volume':'sum','taker_buy_volume':'sum'})
    prev=m5.close.shift();tr=pd.concat([m5.high-m5.low,(m5.high-prev).abs(),(m5.low-prev).abs()],axis=1).max(axis=1)
    atr=tr.ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    atr.index=atr.index+pd.Timedelta(minutes=5)
    z['atr5']=atr.reindex(x.index+pd.Timedelta(minutes=1),method='ffill').to_numpy()
    # UTC day VWAP and volume-weighted 2-sigma band using typical price.
    typ=(x.high+x.low+x.close)/3;day=x.index.normalize();v=x.volume
    vol=v.groupby(day).cumsum().replace(0,np.nan)
    vwap=(typ*v).groupby(day).cumsum()/vol
    variance=(typ**2*v).groupby(day).cumsum()/vol-vwap**2
    sd=np.sqrt(variance.clip(lower=0))
    z['vwap_hi']=vwap+2*sd;z['vwap_lo']=vwap-2*sd
    return z,m5

def round_limit(p,d):
    return round((np.floor(p*100+1e-8) if d==1 else np.ceil(p*100-1e-8))/100,2)

def fvg_at(x,start,end,d):
    """Latest directional gap from sweep onward, not fully crossed since formation."""
    h=x.high.to_numpy();l=x.low.to_numpy()
    for k in range(end,max(start,2)-1,-1):
        if d==1 and l[k]>h[k-2]:
            a,b=h[k-2],l[k]
            if k==end or np.min(l[k+1:end+1])>a:return (a+b)/2
        if d==-1 and h[k]<l[k-2]:
            a,b=h[k],l[k-2]
            if k==end or np.max(h[k+1:end+1])<b:return (a+b)/2
    return None

def create_setups(x,z,m5,cfg):
    if cfg.name=='control':
        return [dict(p,stop_points=3.,target2=10.) for p in original_setups(x)]
    source=x if cfg.tf==1 else m5
    step=cfg.tf;t=x.index;ts=source.index
    c,h,l=(source[k].to_numpy() for k in ('close','high','low'))
    ratio=(source.taker_buy_volume/source.volume.replace(0,np.nan)).to_numpy()
    cc=x.close.to_numpy();ema=z.ema.to_numpy()
    # Known prior swing at source bar open; M5 variant uses M5 pivots.
    if step==5:
        st=market_structure(source)
        zz=z.iloc[::5].copy()
        zz['swing_hi']=st.pivot_hi.shift().to_numpy();zz['swing_lo']=st.pivot_lo.shift().to_numpy()
    else:zz=z
    out=[];seen=set()
    for i in range(1,len(source)-3):
        label=session(ts[i])
        if not label:continue
        for d,suffix in ((1,'lo'),(-1,'hi')):
            extreme=l[i] if d==1 else h[i]
            for family in ('asia','prev','swing'):
                lv=float(zz[f'{family}_{suffix}'].iloc[i])
                if not np.isfinite(lv) or d*(c[i-1]-lv)<0 or d*(lv-extreme)<cfg.depth:continue
                r0=ratio[i] if d==1 else 1-ratio[i];rp=ratio[i-1] if d==1 else 1-ratio[i-1];rn=ratio[i+1] if d==1 else 1-ratio[i+1]
                flow=i if r0>.5 and rp<=.5 else i+1 if rn>.58 else None
                if flow is None:continue
                reclaim=next((j for j in range(i,i+3) if d*(c[j]-lv)>0),None)
                if reclaim is None:continue
                j=max(flow,reclaim);decision=(j+1)*step-1;sweep=(i+1)*step-1
                if session(t[decision])!=label or t[decision].normalize()!=ts[i].normalize():continue
                if d*(cc[decision]-lv)<=0 or not np.isfinite(ema[decision]) or d*(cc[decision]-ema[decision])<=0:continue
                if cfg.entry=='fvg':
                    entry=None
                    for k in range(decision,min(decision+4,len(x)-1)):
                        if session(t[k])!=label or d*(cc[k]-lv)<=0 or d*(cc[k]-ema[k])<=0:break
                        mid=fvg_at(x,sweep,k,d)
                        if mid is not None and d*(cc[k]-round_limit(mid,d))>0:
                            entry=round_limit(mid,d);decision=k;break
                    if entry is None:continue
                else:entry=round_limit((h[i]+l[i])/2,d)
                if decision+1>=len(x) or session(t[decision+1])!=label or d*(cc[decision]-entry)<=0:continue
                if (decision,d) in seen:break
                risk=3.;target2=10.
                if cfg.stop=='atr':
                    a=z.atr5.iloc[decision]
                    # Structural stop outside sweep, round away from entry.
                    stop=round_limit(extreme-d*.5*a,d) if np.isfinite(a) else np.nan
                    risk=d*(entry-stop)
                    if not np.isfinite(risk) or not 2.5-1e-8<=risk<=3.5+1e-8:continue
                if cfg.target=='structure':
                    opp='hi' if d==1 else 'lo'
                    candidates=[d*(z[f'{g}_{opp}'].iloc[decision]-entry) for g in ('swing','vwap')]
                    eligible=[n for n in candidates if np.isfinite(n) and 9<=n<=12]
                    if not eligible:continue
                    target2=round(min(eligible),2)
                seen.add((decision,d))
                out.append(dict(sweep=sweep,signal=decision,side=d,limit=entry,level=lv,level_type=family,session=label,
                    sweep_depth=d*(lv-extreme),flow_type='flip' if flow==i else 'next_impulse',stop_points=risk,target2=target2))
                break
    return sorted(out,key=lambda p:(p['signal'],p['sweep'],-p['side']))

def play(x,p,tape,bps=FEE_BPS):
    t=x.index;j=p['signal'];d=p['side'];entry=p['limit'];e=None;pos=None;end=j
    for k in range(j+1,min(j+WAIT+1,len(t))):
        if session(t[k])!=p['session'] or t[k].normalize()!=t[j].normalize():break
        end=k;hits=np.flatnonzero(d*(tape[k]-entry)<-1e-8)
        if len(hits):e=k;pos=int(hits[0]);break
    if e is None:return None,end
    last=min(e+HOLD-1,len(t)-1);stop=-p['stop_points'];first=False;legs=[];remain=1.
    ctc=d*(ctc_price(entry,d,bps)-entry)
    for k in range(e,last+1):
        moves=d*(tape[k]-entry);cursor=pos if k==e else 0
        while cursor<len(moves) and remain>1e-9:
            target=p['target2'] if first else TP1
            hits=np.flatnonzero((moves[cursor:]<=stop+1e-8)|(moves[cursor:]>=target-1e-8))
            if not len(hits):break
            ix=cursor+int(hits[0]);m=float(moves[ix])
            if m<=stop+1e-8:
                legs.append((remain,m,'ctc' if first else 'stop'));remain=0.;break
            if not first:
                legs.append((PART,TP1,'tp1'));remain-=PART;first=True;stop=ctc
            else:
                legs.append((remain,p['target2'],'tp2'));remain=0.;break
            cursor=ix+1
        if remain<=1e-9:break
        if k==last:
            legs.append((remain,float(moves[-1]),'timeout'));remain=0.;break
    gross=sum(q*m for q,m,_ in legs)
    return dict(entry_index=e,exit_index=k,entry_time=t[e].isoformat(),exit_minute=t[k].isoformat(),side=d,entry=entry,exit=entry+d*gross,
        risk=p['stop_points'],initial_stop=entry-d*p['stop_points'],target2=p['target2'],tp1=first,tp2=any(r=='tp2' for _,_,r in legs),
        reason=legs[-1][-1],ambiguous=False,session=p['session'],level_type=p['level_type'],signal_time=t[j].isoformat(),legs=json.dumps(legs)),k

def replay(x,ps,tape):
    rows=[];busy=-1;counts=Counter()
    for p in ps:
        if p['signal']<busy:counts['blocked']+=1;continue
        q,busy=play(x,p,tape)
        if q is None:counts['unfilled']+=1
        else:rows.append(q);counts['filled']+=1
    return pd.DataFrame(rows),dict(counts)

def audit(root,month,out):
    x=input_features(root,month);z,m5=features(x)
    plans={cfg.name:create_setups(x,z,m5,cfg) for cfg in VARIANTS}
    needed={k for ps in plans.values() for p in ps for k in range(p['signal']+1,min(len(x),p['signal']+WAIT+HOLD))}
    print(month,'setups',{n:len(ps) for n,ps in plans.items()},'minutes',len(needed),flush=True)
    tape,meta=load_prices(root,x,needed);result={}
    for cfg in VARIANTS:
        ps=plans[cfg.name];t,counts=replay(x,ps,tape)
        result[cfg.name]=dict(config=asdict(cfg),setups=len(ps),dispositions=counts,costs={str(b):metrics(t,b) for b in (0,FEE_BPS,1.5,2.)})
        t.to_csv(out/f'{month}_{cfg.name}_trades.csv',index=False)
        pd.DataFrame(ps).to_csv(out/f'{month}_{cfg.name}_setups.csv',index=False)
    m=result['control']['costs']['1.18']
    expect={'2026-10':(8,-8.657),'2026-11':(2,1.743)}[month]
    if m['trades']!=expect[0] or abs(m['net_points']-expect[1])>.005:raise ValueError(f'control mismatch {m}')
    summary=dict(month=month,raw_coverage=meta,results=result,promotion_allowed=False,
          limitations=['One-factor variants; no tuning or selection. Both months already inspected, not new independent test.',
          'FVG midpoint can form up to three M1 bars after confirmation. ATR stop must fit 2.5–3.5 points. Structural target must fit 9–12 or reject.',
          'M5 uses complete 5m candles and M5 confirmed swings. VWAP UTC-day typical-price volume-weighted +/-2 sigma proxy.',
          'Trade-through entry proxy, no queue, spread, latency, impact or funding. CTC kept at Delta base fee in stress reprice.'])
    (out/f'{month}_summary.json').write_text(json.dumps(summary,indent=2))
    print(month,'raw',meta,flush=True)
    for name,r in result.items():print(name,r['setups'],r['dispositions'],r['costs']['1.18'],flush=True)

def main():
    p=argparse.ArgumentParser();p.add_argument('--data',type=Path,required=True);p.add_argument('--month',choices=['2026-10','2026-11'],required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True);audit(a.data,a.month,a.out)
if __name__=='__main__':main()
