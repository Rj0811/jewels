"""Checksum-verified Binance USD-M daily archive downloader and strict readers."""
import argparse
import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
from pathlib import Path
import re
import tempfile
import urllib.error
import urllib.request
import zipfile

from historical_backtest import write_exclusive

BASE_URL="https://data.binance.vision/data/futures/um/daily"
SYMBOLS=("XAUUSDT","XAUTUSDT")
KINDS=("trades","aggTrades","bookDepth","bookTicker","klines","metrics",
       "indexPriceKlines","markPriceKlines","premiumIndexKlines")
MAX_ZIP=256*1024*1024
MAX_CSV=2*1024*1024*1024

def dates(start,end):
    a,b=date.fromisoformat(start),date.fromisoformat(end)
    if not a<=b or (b-a).days>366:raise ValueError("date range must contain 1–367 days")
    if b>=datetime.now(timezone.utc).date():raise ValueError("daily archives must be for completed UTC dates")
    while a<=b:
        yield a.isoformat();a+=timedelta(days=1)

def location(root,symbol,day,kind):
    if symbol not in SYMBOLS or kind not in KINDS or date.fromisoformat(day).isoformat()!=day:
        raise ValueError("unsupported archive key")
    interval=kind.lower().endswith("klines")
    name=f"{symbol}-{'1m' if interval else kind}-{day}.zip"
    return Path(root)/symbol/day/kind/name,f"{BASE_URL}/{kind}/{symbol}{'/1m' if interval else ''}/{name}"

def checksum(path):
    side=path.with_name(path.name+".CHECKSUM")
    if not side.is_file() or side.is_symlink() or path.is_symlink():raise ValueError("checksum or archive missing/unsafe")
    parts=side.read_text(encoding="ascii").split()
    if len(parts)!=2 or not re.fullmatch("[0-9a-fA-F]{64}",parts[0]) or parts[1].lstrip("*")!=path.name:
        raise ValueError("invalid published checksum filename or format")
    h=hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""):h.update(chunk)
    if h.hexdigest()!=parts[0].lower():raise ValueError("archive SHA256 mismatch: "+path.name)
    return h.hexdigest()

def fetch(url,path,limit):
    """Allow only archive URLs constructed above, no redirects off Binance."""
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=None
    try:
        with urllib.request.urlopen(url,timeout=40) as response:
            if not response.geturl().startswith(BASE_URL+"/"):raise ValueError("unexpected archive redirect")
            with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as out:
                temp=Path(out.name);size=0
                while chunk:=response.read(1024*1024):
                    size+=len(chunk)
                    if size>limit:raise ValueError("download exceeds size cap")
                    out.write(chunk)
        if path.exists() or path.is_symlink():raise ValueError("refusing to replace existing archive")
        # Atomic publication without overwriting an existing destination.
        import os
        os.link(temp,path)
    finally:
        if temp is not None:temp.unlink(missing_ok=True)

def download(root,symbol,day,kind):
    path,url=location(root,symbol,day,kind);side=path.with_name(path.name+".CHECKSUM")
    if path.exists():
        if not side.exists():fetch(url+".CHECKSUM",side,4096)
        return dict(status="verified_cached",sha256=checksum(path),bytes=path.stat().st_size)
    try:
        if not side.exists():fetch(url+".CHECKSUM",side,4096)
        fetch(url,path,MAX_ZIP)
    except urllib.error.HTTPError as e:
        if e.code==404:return dict(status="not_available",http_status=404)
        raise
    return dict(status="downloaded",sha256=checksum(path),bytes=path.stat().st_size)

def records(path,fields):
    """Stream a single safe CSV member, validate checksum and schema."""
    path=Path(path);checksum(path)
    if path.stat().st_size>MAX_ZIP:raise ValueError("archive too large")
    with zipfile.ZipFile(path) as z:
        members=z.infolist()
        if len(members)!=1 or members[0].filename!=path.with_suffix(".csv").name or members[0].file_size>MAX_CSV:
            raise ValueError("unexpected archive member or expanded size")
        with z.open(members[0]) as raw:
            r=csv.DictReader(io.TextIOWrapper(raw,encoding="utf-8-sig",newline=""))
            if tuple(r.fieldnames or ())!=tuple(fields):raise ValueError("unexpected CSV schema: "+path.name)
            for row in r:
                if None in row or any(v is None for v in row.values()):raise ValueError("malformed CSV row")
                yield row

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",required=True);p.add_argument("--symbol",choices=SYMBOLS,required=True)
    p.add_argument("--start",required=True);p.add_argument("--end",required=True)
    p.add_argument("--kinds",nargs="+",choices=KINDS,default=list(KINDS));p.add_argument("--manifest",required=True)
    a=p.parse_args();out=Path(a.manifest)
    if out.exists() or out.is_symlink():p.error("manifest already exists")
    results=[]
    for day in dates(a.start,a.end):
        for kind in dict.fromkeys(a.kinds):
            try:r=download(a.root,a.symbol,day,kind)
            except (OSError,ValueError,urllib.error.URLError) as e:r=dict(status="error",reason=str(e))
            row=dict(symbol=a.symbol,date=day,kind=kind,**r);results.append(row);print(day,kind,r["status"],flush=True)
    out.parent.mkdir(parents=True,exist_ok=True)
    write_exclusive(out,dict(entries=results,execution_enabled=False))
    if any(r["status"]=="error" for r in results):raise SystemExit(2)
if __name__=="__main__":main()
