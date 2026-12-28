"""Checksum-verified monthly Binance inputs including untouched July."""
import argparse,sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from download import download
MONTHS=('2026-07','2026-08','2026-09','2026-10','2026-11')
def main():
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True);p.add_argument('--month',choices=MONTHS,required=True);a=p.parse_args()
    base='data/futures/um/monthly'
    tasks=[(a.out,f'{base}/klines/XAUUSDT/1m/XAUUSDT-1m-{a.month}.zip','klines'),(a.out,f'{base}/trades/XAUUSDT/XAUUSDT-trades-{a.month}.zip','trades')]
    with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(lambda t:download(*t),tasks))
if __name__=='__main__':main()
