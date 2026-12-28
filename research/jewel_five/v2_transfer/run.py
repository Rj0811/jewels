"""Transfer three user-strategy ideas individually onto locked V2 direct gate."""
import argparse,json,sys
from pathlib import Path
from collections import Counter
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from direct_audit.run import input_features,candidate_plans,baseline,stats,HORIZON
from discover import FOLDS
from v2.run import make_signals
from v3.run import RULE
from v2_loss_review.run import context,execute,Config as ExitConfig
from retest_entry.run import run_schedule
from session_sweep.run import session
from session_variants.run import fvg_at,round_limit
from exit_analysis.run import load_prices,ctc_price
from delta_cost.reprice import FEE_BPS

def fvg_candidates(x,ps,cf,end):
    """Arm at valid V2 signal close; monitor up to three additional M1 bars.
    First causal directional FVG midpoint within original 5-point anchor zone,
    nonmarketable at confirmation; no widening or chasing. Cancel before
    formation if anchor is invalidated. Reserve pending setup until resolution."""
    result=[];t=x.index
    end=pd.Timestamp(end,tz='UTC')
    for e,last,d,entry,stop in ps:
        i=e-1;a=float(cf.anchor.iloc[i]);c=x.close.iloc[i]
        if not np.isfinite(a) or not 0<d*(c-a)<=5:continue
        plan=None;resolve=i;reason='no_fvg'
        for j in range(i,min(i+4,len(x)-1)):
            resolve=j
            if t[j]>=end or t[j].weekday()>=5:reason='boundary';break
            if j>i and d*((x.low.iloc[j] if d==1 else x.high.iloc[j])-a)<=0:
                reason='anchor_invalidated';break
            mid=fvg_at(x,i,j,d)
            if mid is None:continue
            q=round_limit(mid,d)
            if 0<d*(q-a)<=5 and d*(x.close.iloc[j]-q)>0:
                # Accept next five minutes only if remaining full horizon fits.
                cap=min(j+5,len(x)-HORIZON)
                eligible=[k for k in range(j+1,cap+1) if t[k+HORIZON-1]<end and t[k+HORIZON-1].weekday()<5 and t[k].weekday()<5]
                if eligible:plan=(j,d,q,a,eligible[-1]);reason='armed';break
        result.append((i,plan,reason,resolve))
    return result

def fill_limit(tape,p):
    j,d,entry,a,cap=p
    for k in range(j+1,cap+1):
        hit=np.flatnonzero(d*(tape[k]-entry)<-1e-8)
        if len(hit):return k,int(hit[0]),k
    return None,None,cap

def raw_trade(x,tape,e,last,d,entry,offset=0,partial=False):
    """5-point hard stop, target +5; optional 70/30 at +5/+10; CTC at actual base fee."""
    moves_stop=-5.;remain=1.;first=False;legs=[]
    ctc=d*(ctc_price(entry,d,FEE_BPS)-entry)
    for k in range(e,last+1):
        moves=d*(tape[k]-entry);cursor=offset if k==e else 0
        while cursor<len(moves) and remain>1e-9:
            target=10. if first else 5.
            hits=np.flatnonzero((moves[cursor:]<=moves_stop+1e-8)|(moves[cursor:]>=target-1e-8))
            if not len(hits):break
            ix=cursor+int(hits[0]);m=float(moves[ix])
            if m<=moves_stop+1e-8:
                legs.append((remain,m,'ctc' if first else 'stop'));remain=0.;break
            if not first:
                first=True;q=.7 if partial else 1.;legs.append((q,5.,'tp1'));remain-=q
                if partial:moves_stop=ctc
            else:
                legs.append((remain,10.,'tp2'));remain=0.
            cursor=ix+1
        if remain<=1e-9:break
        if k==last:legs.append((remain,float(moves[-1]),'timeout'));remain=0.
    gross=sum(q*m for q,m,_ in legs)
    return dict(entry_index=e,exit_index=k,entry_time=x.index[e].isoformat(),exit_minute=x.index[k].isoformat(),side=d,
       entry=entry,exit=entry+d*gross,initial_stop=entry-d*5,risk=5.,tp1=first,tp2=any(r=='tp2' for _,_,r in legs),
       reason=legs[-1][-1],ambiguous=False,legs=json.dumps(legs))

def replay_fvg(x,tape,plans):
    busy=-1;rows=[];counts=Counter()
    for i,p,reason,res in plans:
        if i<busy:counts['blocked']+=1;continue
        if p is None:busy=res;counts[reason]+=1;continue
        e,offset,busy=fill_limit(tape,p)
        if e is None:counts['unfilled']+=1;continue
        j,d,entry,a,cap=p
        q=raw_trade(x,tape,e,e+HORIZON-1,d,entry,offset);busy=q['exit_index'];counts['filled']+=1
        q.update(signal_index=i,fvg_confirmation=j,anchor=a);rows.append(q)
    return pd.DataFrame(rows),dict(counts)

def replay_partial(x,tape,gate):
    busy=0;rows=[];counts=Counter()
    for i,p,reason,res in gate:
        if i<busy:counts['blocked']+=1;continue
        if p is None:busy=res;counts[reason]+=1;continue
        e,last,d,entry,stop=p
        if abs(tape[e][0]-entry)>1e-7:raise ValueError('raw direct entry mismatch')
        q=raw_trade(x,tape,e,last,d,entry,partial=True);busy=q['exit_index'];rows.append(q);counts['filled']+=1
    return pd.DataFrame(rows),dict(counts)

def audit(root,month,out):
    x=input_features(root,month);sig=make_signals(x)[RULE];cf=context(x,sig)
    folds=FOLDS if month=='2026-11' else {'all_october':('2026-10-01','2026-11-01')}
    planned={f:(*candidate_plans(x,sig,cf,*bounds),) for f,bounds in folds.items()}
    fp={f:fvg_candidates(x,planned[f][0],cf,bounds[1]) for f,bounds in folds.items()}
    needed={k for ps,_ in planned.values() for e,last,*_ in ps for k in range(e,last+1)}
    for ps in fp.values():
        for _,p,_,_ in ps:
            if p:needed.update(range(p[0]+1,p[-1]+HORIZON))
    print(month,'required',len(needed),'fvg candidates',sum(p is not None for ps in fp.values() for _,p,_,_ in ps),flush=True)
    tape,meta=load_prices(root,x,needed);print(month,'coverage',meta,flush=True)
    names=('original_v2','direct_gate','fvg_entry','session_filter','partial_runner')
    allrows={n:[] for n in names};result={}
    for f,(ps,gs) in planned.items():
        b=baseline(x,ps,tape);g,gc=run_schedule(x,gs,cf,tape)
        # Session filter only changes eligibility; execution/stop/target unchanged.
        sg=[r for r in gs if session(x.index[r[0]+1])]
        s,sc=run_schedule(x,sg,cf,tape)
        fv,fc=replay_fvg(x,tape,fp[f]);p,pc=replay_partial(x,tape,gs)
        data={'original_v2':(b,{}),'direct_gate':(g,gc),'fvg_entry':(fv,fc),'session_filter':(s,sc),'partial_runner':(p,pc)}
        result[f]={}
        for n,(t,counts) in data.items():
            allrows[n].append(t);t.to_csv(out/f'{month}_{f}_{n}.csv',index=False)
            result[f][n]=dict(**stats(t),dispositions=counts)
    full={n:stats(pd.concat(z,ignore_index=True)) for n,z in allrows.items()}
    expect={'2026-10':(364,-414.785,193,-167.225),'2026-11':(356,-143.749,139,20.125)}[month]
    for n,nt,net in [('original_v2',*expect[:2]),('direct_gate',*expect[2:])]:
        m=full[n]['costs']['1.18']
        if m['trades']!=nt or abs(m['net_points']-net)>.005:raise ValueError(f'control mismatch {n} {m}')
    summary=dict(month=month,raw_coverage=meta,folds=result,full=full,promotion_allowed=False,
      limitations=['One change at a time relative to locked direct gate. October and November reused, not independent.',
       'FVG replaces next-open gate with first confirmed directional M1 FVG midpoint within original anchor zone, may wait 3 bars and then 5-minute limit; no session restriction.',
       'Session filter applies to next-open entry time, allows exits outside session. Partial runner has original fixed 5-stop and 60-minute holding.',
       'Raw-print trade-through proxy, no queue/spread/latency/impact/funding. CTC remains at 1.18 bps during stress reprice.'])
    (out/f'{month}_summary.json').write_text(json.dumps(summary,indent=2))
    for n,r in full.items():print(month,n,r['costs']['1.18'],flush=True)

def main():
    p=argparse.ArgumentParser();p.add_argument('--data',type=Path,required=True);p.add_argument('--month',choices=['2026-10','2026-11'],required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True);audit(a.data,a.month,a.out)
if __name__=='__main__':main()
