"""Checksum verified Binance USD-M XAUUSDT archives."""
import argparse,hashlib,subprocess
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
MONTHS=('2026-05','2026-09','2026-10','2026-11')
def download(root,category,path):
    dest=root/category/path.split('/')[-1]
    dest.parent.mkdir(parents=True,exist_ok=True)
    for suffix in ('','.CHECKSUM'):
        target=Path(str(dest)+suffix)
        if not target.exists():
            tmp=Path(str(target)+'.partial')
            subprocess.run(['curl','-fSL','--retry','2','--connect-timeout','20','--max-time','900','https://data.binance.vision/'+path+suffix,'-o',str(tmp)],check=True)
            tmp.replace(target)
    with dest.open('rb') as f: actual=hashlib.file_digest(f,'sha256').hexdigest()
    if actual!=Path(str(dest)+'.CHECKSUM').read_text().split()[0]:raise ValueError(f'checksum mismatch {dest}')
    print('verified',dest,flush=True)
def main():
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True);p.add_argument('--month',choices=MONTHS,required=True);a=p.parse_args()
    base='data/futures/um/monthly'
    files=[('klines',f'{base}/klines/XAUUSDT/1m/XAUUSDT-1m-{a.month}.zip'),('trades',f'{base}/trades/XAUUSDT/XAUUSDT-trades-{a.month}.zip')]
    with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(lambda v:download(a.out,*v),files))
if __name__=='__main__':main()
