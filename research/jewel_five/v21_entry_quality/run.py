"""Frozen entry quality tests: no fitting, raw tick schedule replay."""
import argparse,json,sys
from pathlib import Path
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from direct_audit.run import input_features,candidate_plans,stats
from discover import FOLDS
from v2.run import make_signals
from v3.run import RULE
from v2_loss_review.run import context
from v2_combined.run import session_gate
from v2_transfer.run import replay_partial
from v2_forensics.run import CONTROL
from exit_analysis.run import load_prices
from delta_cost.reprice import FEE_BPS

MONTHS=('2026-08','2026-09','2026-10','2026-11')
NAMES=('control','flow_le58','body_le2atr','both')
PRIMARY='flow_le58' # predeclared primary; both/body comparisons secondary

def eligible(flow,body,name):
    # direction-signed flow = 2*directional 5-min taker ratio - 1
    f=np.isfinite(flow) and flow<=.16+1e-12
    b=np.isfinite(body) and body<=2.
    if name=='control':return True
    if name=='flow_le58':return bool(f)
    if name=='body_le2atr':return bool(b)
    if name=='both':return bool(f and b)
    raise ValueError(name)

def gate_schedule(gate,cf,name):
    flow=cf.flow.to_numpy();body=cf.body_atr.to_numpy()
    return [r for r in gate if eligible(flow[r[0]],body[r[0]],name)]

def audit(root,month,out):
    x=input_features(root,month);sig=make_signals(x)[RULE];cf=context(x,sig)
    folds=FOLDS if month=='2026-11' else {'full_month':(month+'-01',(pd.Timestamp(month+'-01')+pd.offsets.MonthBegin(1)).strftime('%Y-%m-%d'))}
    gs={f:session_gate(x,candidate_plans(x,sig,cf,*bounds)[1]) for f,bounds in folds.items()}
    needed={k for gate in gs.values() for _,p,_,_ in gate if p for k in range(p[0],p[1]+1)}
    tape,meta=load_prices(root,x,needed);print(month,'coverage',meta,flush=True)
    allrows={n:[] for n in NAMES};parts={}
    for f,gate in gs.items():
        parts[f]={}
        for n in NAMES:
            selected=gate_schedule(gate,cf,n)
            t,counts=replay_partial(x,tape,selected)
            if len(t):
                s=t.entry_index.to_numpy(dtype=int)-1
                t['flow']=cf.flow.iloc[s].to_numpy()
                t['body_atr']=cf.body_atr.iloc[s].to_numpy()
                if not all(eligible(a,b,n) for a,b in zip(t.flow,t.body_atr)):raise ValueError('filter mismatch')
                if len(t)>1 and not np.all(t.entry_index.to_numpy()[1:]>t.exit_index.to_numpy()[:-1]):raise ValueError('overlap')
            t['month']=month;t['fold']=f
            allrows[n].append(t)
            t.to_csv(out/f'{month}_{f}_{n}.csv',index=False)
            parts[f][n]=dict(**stats(t),candidate_signals=len(gate),rejected_signals=len(gate)-len(selected),
                rejected_valid_plans=sum(p is not None for _,p,_,_ in gate)-sum(p is not None for _,p,_,_ in selected),dispositions=counts)
    full={};trades={}
    for n,z in allrows.items():
        t=pd.concat(z,ignore_index=True);trades[n]=t
        t.to_csv(out/f'{month}_{n}_all.csv',index=False)
        full[n]=dict(**stats(t),stops=int((t.reason=='stop').sum()) if len(t) else 0)
    if month in CONTROL:
        nt,net=CONTROL[month];m=full['control']['costs']['1.18']
        if m['trades']!=nt or abs(m['net_points']-net)>.005:raise ValueError('control mismatch')
    base=set(trades['control'].entry_time) if len(trades['control']) else set()
    for n,t in trades.items():
        taken=set(t.entry_time) if len(t) else set()
        full[n]['schedule_comparison']=dict(new_entries=len(taken-base),omitted_control_entries=len(base-taken),shared_entries=len(base&taken))
    summary=dict(month=month,role='untouched_earlier_month' if month=='2026-08' else 'exploratory_previously_inspected',
        raw_coverage=meta,folds=parts,full=full,primary=PRIMARY,fee_bps=FEE_BPS,
        promotion_allowed=False,limitations=['August was not used in this research sequence; earlier chronological transfer, not prospective validation.',
        'All gates apply to completed signal candle with no threshold fitting; September-November exploratory.',
        'Full independent one-position replay; rejected signals do not reserve the scheduler.',
        'Binance raw prints with assumed Delta fees, no actual spread, queue, funding, impact or latency. Stress fees reprice same exit path.'])
    (out/f'{month}_summary.json').write_text(json.dumps(summary,indent=2,allow_nan=False))
    for n,z in full.items():print(month,n,z['costs']['1.18'],z['schedule_comparison'],flush=True)
    return summary

def main():
    p=argparse.ArgumentParser();p.add_argument('--data',type=Path,required=True);p.add_argument('--month',choices=MONTHS,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True);audit(a.data,a.month,a.out)
if __name__=='__main__':main()
