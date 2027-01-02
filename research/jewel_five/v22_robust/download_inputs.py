import argparse,sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from download import download
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True);p.add_argument('--month',choices=['2026-04']+[f'2026-{m:02d}' for m in range(7,13)],required=True);a=p.parse_args()
    base='data/futures/um/monthly';m=a.month
    args=[(a.out,f'{base}/klines/XAUUSDT/1m/XAUUSDT-1m-{m}.zip','klines'),(a.out,f'{base}/trades/XAUUSDT/XAUUSDT-trades-{m}.zip','trades')]
    with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(lambda t:download(*t),args))
