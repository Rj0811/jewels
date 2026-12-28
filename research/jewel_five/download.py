"""Download and verify the exact public Binance November research inputs."""
import argparse
import calendar
import hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess

def download(root, path, category):
    dest = root / category / path.split("/")[-1]
    dest.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", ".CHECKSUM"):
        target = Path(str(dest) + suffix)
        if not target.exists():
            tmp = Path(str(target) + ".partial")
            subprocess.run(["curl","-fSL","--retry","3","--connect-timeout","20",
                            "--max-time","900","https://data.binance.vision/"+path+suffix,
                            "-o",str(tmp)],check=True)
            tmp.replace(target)
    with dest.open("rb") as f:
        actual = hashlib.file_digest(f,"sha256").hexdigest()
    expected = Path(str(dest)+".CHECKSUM").read_text().split()[0]
    if actual != expected:
        raise ValueError(f"checksum mismatch: {dest}")
    print(f"verified {dest}",flush=True)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--month",default="2026-11")
    a=p.parse_args()
    year,month=map(int,a.month.split("-"))
    base="data/futures/um"
    tasks=[]
    for kind in ("klines","indexPriceKlines","markPriceKlines","premiumIndexKlines"):
        tasks.append((a.out,f"{base}/monthly/{kind}/XAUUSDT/1m/XAUUSDT-1m-{a.month}.zip",kind))
    for kind in ("trades","aggTrades","fundingRate"):
        tasks.append((a.out,f"{base}/monthly/{kind}/XAUUSDT/XAUUSDT-{kind}-{a.month}.zip",kind))
    for kind in ("metrics","bookDepth"):
        for day in range(1,calendar.monthrange(year,month)[1]+1):
            tasks.append((a.out,f"{base}/daily/{kind}/XAUUSDT/XAUUSDT-{kind}-{a.month}-{day:02}.zip",kind))
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda task:download(*task),tasks))
if __name__=="__main__": main()
