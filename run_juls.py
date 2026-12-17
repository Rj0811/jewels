import json
import argparse
import time
from pathlib import Path
import pandas as pd
from scripts.juls import generate
from scripts.conservative_execution import execute,summarize

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--smoke",action="store_true")
    args=parser.parse_args()
    root=Path("juls-results") / ("smoke" if args.smoke else "full"); root.mkdir(parents=True,exist_ok=True)
    report={}
    for split in ("extended","unseen"):
        files=sorted(Path("data/xauusd",split,"5m").glob("*.csv"))
        started=time.monotonic()
        if not files: raise FileNotFoundError(f"No 5m CSV files for {split}")
        print(f"Loading {split}: {len(files)} files",flush=True)
        raw=pd.concat([pd.read_csv(p) for p in files])
        raw["timestamp"]=pd.to_datetime(raw.timestamp,utc=True)+pd.Timedelta(minutes=5)
        raw=raw.drop_duplicates("timestamp").set_index("timestamp").sort_index()
        assert raw.index.is_unique and raw.index.is_monotonic_increasing
        for col in ("open","high","low","close"):
            raw[col]=pd.to_numeric(raw[col],errors="raise")
        if args.smoke: raw=raw.loc[raw.index<raw.index[0]+pd.Timedelta(days=30)]
        print(f"Generating {split}: {len(raw)} candles",flush=True)
        signals,counts=generate(raw)
        # Prefix invariance check: future candles must not change historical signals.
        n=len(raw)//2
        prefix,_=generate(raw.iloc[:n])
        pd.testing.assert_frame_equal(prefix,signals.iloc[:n])
        signals.to_csv(root/f"{split}-signals.csv")
        report[split]=dict(start=str(raw.index[0]),end=str(raw.index[-1]),bars=len(raw),counts=counts,costs={})
        for cost in (1,2,4):
            trades=execute(signals,cost_bps=cost,exit_profile="one_r_structure")
            trades.to_csv(root/f"{split}-{cost}bps-trades.csv",index=False)
            summary=summarize(trades)
            if len(trades):
                summary["monthly_r"]=trades.groupby(pd.to_datetime(trades.exit_time,utc=True).dt.strftime("%Y-%m")).r_multiple.sum().to_dict()
            report[split]["costs"][str(cost)]=summary
        report[split]["seconds"]=time.monotonic()-started
        (root/"report.json").write_text(json.dumps(report,indent=2))
        print(json.dumps(report[split],indent=2),flush=True)
    (root/"report.json").write_text(json.dumps(report,indent=2))
if __name__=="__main__": main()
