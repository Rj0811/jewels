"""Frozen V2 session-filter + 70/30 profit runner; no parameter selection."""
import argparse,json,sys
from pathlib import Path
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from direct_audit.run import input_features,candidate_plans,baseline,stats
from discover import FOLDS
from v2.run import make_signals
from v3.run import RULE
from v2_loss_review.run import context
from retest_entry.run import run_schedule
from session_sweep.run import session
from v2_transfer.run import replay_partial
from exit_analysis.run import load_prices
from delta_cost.reprice import FEE_BPS

NAMES=('original_v2','direct_gate','session_filter','partial_runner','combined')

def session_gate(x,gs):
    return [r for r in gs if session(x.index[r[0]+1])]

def audit(root,month,out):
    x=input_features(root,month);sig=make_signals(x)[RULE];cf=context(x,sig)
    folds=FOLDS if month=='2026-11' else {'full_month':(f'{month}-01',(pd.Timestamp(month+'-01')+pd.offsets.MonthBegin(1)).strftime('%Y-%m-%d'))}
    planned={f:candidate_plans(x,sig,cf,*bounds) for f,bounds in folds.items()}
    needed={k for ps,_ in planned.values() for e,last,*_ in ps for k in range(e,last+1)}
    print(month,'required minutes',len(needed),flush=True)
    tape,meta=load_prices(root,x,needed);print(month,'coverage',meta,flush=True)
    allrows={n:[] for n in NAMES};results={}
    for f,(ps,gs) in planned.items():
        b=baseline(x,ps,tape);g,gc=run_schedule(x,gs,cf,tape)
        sg=session_gate(x,gs);s,sc=run_schedule(x,sg,cf,tape)
        p,pc=replay_partial(x,tape,gs);c,cc=replay_partial(x,tape,sg)
        data={'original_v2':(b,{}),'direct_gate':(g,gc),'session_filter':(s,sc),'partial_runner':(p,pc),'combined':(c,cc)}
        results[f]={}
        for n,(t,counts) in data.items():
            allrows[n].append(t);t.to_csv(out/f'{month}_{f}_{n}.csv',index=False)
            results[f][n]=dict(**stats(t),dispositions=counts)
    full={n:stats(pd.concat(z,ignore_index=True)) for n,z in allrows.items()}
    expected={'2026-10':[(364,-414.785),(193,-167.225),(52,-40.599),(183,-155.316)],
              '2026-11':[(356,-143.749),(139,20.125),(41,16.784),(129,35.767)]}
    if month in expected:
        for n,(nt,net) in zip(NAMES,expected[month]):
            m=full[n]['costs']['1.18']
            if m['trades']!=nt or abs(m['net_points']-net)>.005:raise ValueError(f'control mismatch {n}: {m}')
    t=pd.concat(allrows['combined'],ignore_index=True)
    breakdown={}
    if len(t):
        # Entry session label based on UTC timestamp, outcomes held to original horizon.
        t['session']=pd.to_datetime(t.entry_time,utc=True).map(session)
        breakdown['session']={k:stats(z) for k,z in t.groupby('session')}
        breakdown['side']={str(k):stats(z) for k,z in t.groupby('side')}
        net=t.side*(t.exit-t.entry)-FEE_BPS*(t.entry+t.exit)/10000
        breakdown['exit_reasons']={str(k):dict(trades=int(len(z)),net_points=round(float(net.loc[z.index].sum()),3)) for k,z in t.groupby('reason')}
    summary=dict(month=month,raw_coverage=meta,folds=results,full=full,combined_breakdown=breakdown,
        fee_bps=FEE_BPS,locked=dict(entry_max_distance=5,entry_windows_utc=['07:00-10:30','13:00-17:00'],stop=5,tp1=5,tp1_fraction=.7,tp2=10,max_hold_minutes=60),
        promotion_allowed=False,limitations=['Fixed combined strategy defined before September outcomes. September new to this research; Oct/Nov reused.',
        'Binance raw prints, idealized next-open entry and target touch, first stop crossing; no actual Delta fills, spread/queue/latency/funding/impact.',
        'Weekend exclusion UTC, no overlap; November earlier partition boundaries retained, September/October full month.',
        '70% at +5, 30% at +10 or fee-adjusted stop; stress fee reprices decisions made at 1.18 bps, CTC does not retune.'])
    (out/f'{month}_summary.json').write_text(json.dumps(summary,indent=2))
    for n,z in full.items():print(month,n,z['costs']['1.18'],flush=True)

def main():
    p=argparse.ArgumentParser();p.add_argument('--data',type=Path,required=True);p.add_argument('--month',choices=['2026-09','2026-10','2026-11'],required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True);audit(a.data,a.month,a.out)
if __name__=='__main__':main()
