#!/usr/bin/env python3
"""Audit and load the checked-in TickerLayer XAUUSD OHLCV CSV dataset.

Run from the repository root:
    python scripts/audit_xauusd_dataset.py
    python scripts/audit_xauusd_dataset.py --timeframe 1m
"""
from __future__ import annotations

import argparse
import csv
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "data" / "xauusd" / "tickerlayer"
INTERVALS = {"1m": timedelta(minutes=1), "5m": timedelta(minutes=5),
             "15m": timedelta(minutes=15), "1h": timedelta(hours=1)}
NAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})\.csv$")


def parse_timestamp(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("timestamp is missing timezone")
    return dt.astimezone(timezone.utc)


def load_bars(timeframe: str) -> list[dict]:
    """Load all bars for a timeframe, sorted and deduplicated by UTC timestamp."""
    if timeframe not in INTERVALS:
        raise ValueError(f"unsupported timeframe: {timeframe}")
    by_time = {}
    for path in sorted((ROOT / timeframe).glob("*.csv")):
        with path.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                ts = parse_timestamp(row["timestamp"])
                by_time[ts] = {
                    "timestamp": ts,
                    "open": float(row["open"]), "high": float(row["high"]),
                    "low": float(row["low"]), "close": float(row["close"]),
                    "volume": float(row["volume"]) if row.get("volume") else None,
                }
    return [by_time[k] for k in sorted(by_time)]


def audit_timeframe(timeframe: str) -> dict:
    step = INTERVALS[timeframe]
    paths = sorted((ROOT / timeframe).glob("*.csv"))
    seen = set()
    all_times = []
    errors, file_rows = [], []
    total_rows = 0

    for path in paths:
        match = NAME_RE.match(path.name)
        if not match:
            errors.append(f"{path}: filename must be YYYY-MM-DD_YYYY-MM-DD.csv")
            continue
        start_day, end_day = (datetime.fromisoformat(x).date() for x in match.groups())
        previous = None
        rows = 0
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            expected = ["timestamp", "open", "high", "low", "close", "volume"]
            if reader.fieldnames != expected:
                errors.append(f"{path}: unexpected CSV header {reader.fieldnames}")
                continue
            for line_no, row in enumerate(reader, start=2):
                try:
                    ts = parse_timestamp(row["timestamp"])
                    o, h, low, c = (float(row[k]) for k in ("open", "high", "low", "close"))
                    vol = float(row["volume"]) if row["volume"] else None
                    if not all(math.isfinite(x) for x in (o, h, low, c)):
                        raise ValueError("non-finite OHLC")
                    if vol is not None and not math.isfinite(vol):
                        raise ValueError("non-finite volume")
                    if h < max(o, c, low) or low > min(o, c, h):
                        errors.append(f"{path}:{line_no}: invalid OHLC envelope")
                    if ts.minute % (int(step.total_seconds()) // 60) != 0 or ts.second or ts.microsecond:
                        errors.append(f"{path}:{line_no}: timestamp not aligned to {timeframe}")
                    if not (start_day <= ts.date() <= end_day):
                        errors.append(f"{path}:{line_no}: timestamp outside filename date range")
                    if previous is not None and ts <= previous:
                        errors.append(f"{path}:{line_no}: timestamps not strictly ascending")
                    if ts in seen:
                        errors.append(f"{path}:{line_no}: duplicate timestamp across files")
                    previous = ts
                    seen.add(ts)
                    all_times.append(ts)
                    rows += 1
                    total_rows += 1
                except (KeyError, TypeError, ValueError) as exc:
                    errors.append(f"{path}:{line_no}: {exc}")
        file_rows.append((path.name, rows))

    all_times.sort()
    gaps = []
    for left, right in zip(all_times, all_times[1:]):
        delta = right - left
        if delta > step:
            gaps.append({"from": left.isoformat(), "to": right.isoformat(),
                         "missing_intervals": int(delta.total_seconds() // step.total_seconds()) - 1})
    return {
        "timeframe": timeframe, "files": len(paths), "rows": total_rows,
        "first": all_times[0].isoformat() if all_times else None,
        "last": all_times[-1].isoformat() if all_times else None,
        "duplicate_count": total_rows - len(seen), "gap_count": len(gaps),
        "largest_gaps": sorted(gaps, key=lambda x: x["missing_intervals"], reverse=True)[:10],
        "file_rows": file_rows, "errors": errors,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeframe", choices=[*INTERVALS, "all"], default="all")
    args = parser.parse_args()
    frames = list(INTERVALS) if args.timeframe == "all" else [args.timeframe]
    failed = False
    for timeframe in frames:
        result = audit_timeframe(timeframe)
        print(f"\n{timeframe}: {result['files']} files, {result['rows']} bars")
        print(f"range: {result['first']} -> {result['last']}")
        print(f"gaps: {result['gap_count']} (reported, not automatically treated as errors; market closures/source gaps are possible)")
        for item in result["largest_gaps"]:
            print(f"  gap {item['missing_intervals']} bars: {item['from']} -> {item['to']}")
        if result["errors"]:
            failed = True
            print(f"ERRORS ({len(result['errors'])}):")
            for error in result["errors"]:
                print(f"  - {error}")
        else:
            print("structural checks: PASS")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
