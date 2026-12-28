"""Local, read-only inspector for Binance replay reports and their exact source archives."""
import argparse
from bisect import bisect_left
from decimal import Decimal
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import math
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from binance_archive import SYMBOLS, checksum, location
from binance_replay import (POLICIES, VERSION, bad_between, evidence, eligible,
                            load_candles, load_depth, load_tape, outcome,
                            reconcile, revision, schedule, start_ms)
from historical_backtest import collect

ASSETS = Path(__file__).with_name("binance_dashboard_assets")
MAX_REPORT = 128 * 1024 * 1024
SETTINGS = set("tick cost_points stress_cost_points window_seconds bucket_ticks stack_min_volume horizon_minutes latency_ms max_entry_wait_ms max_trade_age_ms max_depth_age_ms delta_threshold depth_threshold".split())


def read_report(path):
    path = Path(path)
    if path.stat().st_size > MAX_REPORT:
        raise ValueError("report exceeds 128 MiB")
    data = json.loads(path.read_text(encoding="utf-8"))
    if (data.get("version") != VERSION or data.get("revision") != revision()
            or data.get("symbol") not in SYMBOLS or data.get("execution_enabled") is not False
            or data.get("live_trading_ready") is not False or data.get("live_probability") is not None):
        raise ValueError("unsupported report revision or safety flags; regenerate with matching replay code")
    cfg = data["settings"]
    if (set(cfg) != SETTINGS or any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in cfg.values())
            or cfg["stress_cost_points"] <= cfg["cost_points"] or cfg["horizon_minutes"] > 480
            or cfg["window_seconds"] > 3600 or cfg["bucket_ticks"] > 100
            or max(cfg["delta_threshold"], cfg["depth_threshold"]) > 1
            or any(type(cfg[k]) is not int for k in ("window_seconds", "bucket_ticks", "horizon_minutes", "latency_ms", "max_entry_wait_ms", "max_trade_age_ms", "max_depth_age_ms"))):
        raise ValueError("invalid replay settings")
    days = data["days"]
    if not 1 <= len(days) <= 31 or len({d["day"] for d in days}) != len(days):
        raise ValueError("invalid report days")
    for d in days:
        location(".", data["symbol"], d["day"], d["tape_kind"])
        if d["symbol"] != data["symbol"] or d["tape_kind"] not in ("trades", "aggTrades"):
            raise ValueError("invalid day source")
        if set(d["policies"]) != set(POLICIES) or any(schedule(d["ledger"], p, cfg) != d["policies"][p] for p in POLICIES):
            raise ValueError("stored policy decisions do not reproduce")
    return data


def replay_frames(tape, c, r, bad, end, cfg):
    """Observed OHLC buckets only; omit prints beyond the modeled exit or trusted prefix.
    The timestamp is the last included print, not the start of the bucket.
    """
    trigger = c["trigger_ts"] * 1000
    horizon = min(end, trigger + cfg["horizon_minutes"] * 60000)
    limit = min(horizon, r.get("exit_ms", horizon))
    resolution = max(1000, math.ceil((limit - trigger) / 3600000) * 1000)
    frames = []
    entry = r.get("entry_ms")
    last = entry
    gap = None
    if r.get("reason") == "unreconciled_entry_minute":
        return [], resolution, trigger
    for i in range(bisect_left(tape.times, trigger), bisect_left(tape.times, limit + (r.get("reason") in ("target", "stop")))):
        t, price = tape.times[i], tape.prices[i]
        if entry is not None and t >= entry:
            if t - last > cfg["max_trade_age_ms"] or bad_between(bad, last, t + 1):
                gap = last
                break
            last = t
        # Split at entry, minute boundaries, and final exit; never include later prints at same timestamp after crossing.
        crossing = (r.get("status") == "complete" and r.get("reason") in ("stop", "target")
                    and t == r["exit_ms"] and (price <= r["initial_stop"] if c["side"] == "BUY" and r["reason"] == "stop"
                    else price >= r["initial_stop"] if r["reason"] == "stop"
                    else price >= r["target"] if c["side"] == "BUY" else price <= r["target"]))
        key = ((t - trigger) // resolution, t // 60000, entry is not None and t >= entry, crossing)
        if not frames or frames[-1]["key"] != key:
            frames.append(dict(key=key, first_ms=t, ts=t, open=price, high=price, low=price, close=price, count=1))
        else:
            f = frames[-1]; f.update(ts=t, high=max(f["high"], price), low=min(f["low"], price), close=price, count=f["count"]+1)
        if crossing:
            break
    if r.get("status") == "censored" and gap is None:
        gap = last if last is not None else trigger
    for f in frames:
        del f["key"]
    return frames, resolution, gap


class Inspector:
    def __init__(self, root, reports):
        self.root = Path(root)
        self.reports = [(Path(p).name, read_report(p)) for p in reports]

    def catalog(self):
        return [dict(id=i, name=name, symbol=r["symbol"], days=[d["day"] for d in r["days"]],
                     settings=r["settings"], revision=r["revision"], limitations=r["limitations"]) for i, (name, r) in enumerate(self.reports)]

    def lookup(self, report, day):
        if not 0 <= report < len(self.reports):
            raise ValueError("unknown report")
        r = self.reports[report][1]
        d = next((d for d in r["days"] if d["day"] == day), None)
        if d is None:
            raise ValueError("unknown day")
        return r, d

    def day(self, report, day):
        r, d = self.lookup(report, day)
        rows = []
        for i, row in enumerate(d["ledger"]):
            c, ref = row["candidate"], row["reference"]
            rows.append(dict(index=i, model=c["model"], side=c["side"], zone=c["zone"], trigger_ts=c["trigger_ts"],
                             status=ref["status"], reason=ref["reason"], net_points=ref.get("net_points"),
                             decisions={p:d["policies"][p]["decisions"][i]["disposition"] for p in POLICIES}))
        return dict(rows=rows, policies={p:{k:v for k,v in d["policies"][p].items() if k != "decisions"} for p in POLICIES},
                    reconciliation=d["reconciliation"], coverage=d["coverage"], tape_kind=d["tape_kind"],
                    source_hashes=d["source_hashes"])

    @lru_cache(maxsize=1)
    def source(self, report, day):
        r, d = self.lookup(report, day)
        start = start_ms(day)
        paths = {k:location(self.root, r["symbol"], day, k)[0] for k in (d["tape_kind"], "klines", "bookDepth")}
        if {k:checksum(p) for k,p in paths.items()} != d["source_hashes"]:
            raise ValueError("archive hashes differ from report: replay blocked")
        tape = load_tape(paths[d["tape_kind"]], d["tape_kind"], start)
        bars, expected = load_candles(paths["klines"], start)
        bad, audit = reconcile(tape, expected)
        books = load_depth(paths["bookDepth"], start)
        if audit != d["reconciliation"] or {str(k):v for k,v in bad.items()} != d["unreconciled_minutes"]:
            raise ValueError("archive reconciliation differs from report")
        signals, coverage = collect(bars, start//1000, start//1000+86400, lambda _:None, r["settings"]["tick"])
        if [c for _,c in signals] != [x["candidate"] for x in d["ledger"]] or coverage != d["coverage"]:
            raise ValueError("candidate generation differs from report")
        cvd = {}; total = Decimal(0); valid = True
        for t in sorted(expected):
            valid = valid and t not in bad
            m = tape.minute.get(t)
            if m is not None:
                total += 2*m[5]-m[4]
            cvd[t+60000] = float(total) if valid else None
        return tape, bars, bad, books, sorted(books), cvd

    def trade(self, report, day, index):
        r, d = self.lookup(report, day)
        if not 0 <= index < len(d["ledger"]):
            raise ValueError("unknown candidate")
        cfg = r["settings"]; row = d["ledger"][index]; c = row["candidate"]
        tape, bars, bad, books, bt, cvd = self.source(report, day)
        start = start_ms(day); end = start+86400000; trigger = c["trigger_ts"]*1000
        e = evidence(tape, books, bt, bad, trigger, start, cfg); e["session_cvd"] = cvd.get(trigger)
        ref = outcome(tape, c, bad, end, cfg)
        if e != row["evidence"] or ref != row["reference"]:
            raise ValueError("selected candidate evidence or outcome differs from report")
        frames, resolution, gap = replay_frames(tape, c, ref, bad, end, cfg)
        # Pure, independent counterfactuals; original reference remains unchanged.
        from binance_exit_research import EXITS, RULES, alternative, post_stop
        alternatives = {mode:alternative(tape,bars,bad,c,ref,cfg,mode) for mode in EXITS}
        post = post_stop(tape,bad,c,ref,cfg,include_frames=True)
        context = [dict(ts=b.ts*1000, open=b.open, high=b.high, low=b.low, close=b.close,
                        unreconciled=b.ts*1000 in bad) for b in bars if trigger-30*60000 <= b.ts*1000 < trigger]
        setup = c["setup"]; bull = c["side"] == "BUY"
        extreme = setup["zone_low"] if bull else setup["zone_high"]
        if setup["raid"]:
            extreme = (min if bull else max)(extreme, setup["raid"]["extreme"])
        return dict(candidate=c, evidence=e, reference=ref, settings=cfg,
                    decisions={p:dict(filter_reason=eligible(p,c,e,cfg), disposition=d["policies"][p]["decisions"][index]["disposition"]) for p in POLICIES},
                    context=context, frames=frames, resolution_ms=resolution, gap_ms=gap,
                    end_ms=min(end, ref.get("exit_ms", trigger+cfg["horizon_minutes"]*60000)),
                    stop_extreme=extreme, verification="Source hashes, reconciliation, candidate generation and selected evidence/outcome reproduced",
                    tape_kind=d["tape_kind"], exit_alternatives=alternatives,
                    exit_rules=RULES, post_stop=post, execution_enabled=False)


def handler(inspector):
    class Handler(BaseHTTPRequestHandler):
        def send(self, status, body, mime):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)
        def result(self, status, data):
            self.send(status, json.dumps(data, allow_nan=False).encode(), "application/json; charset=utf-8")
        def do_GET(self):
            try:
                if self.headers.get("Host") not in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"):
                    self.result(403, {"error":"local host required"}); return
                path = urlsplit(self.path); q = parse_qs(path.query, strict_parsing=True)
                if path.path in ("/", "/app.js", "/style.css"):
                    name, mime = {"/":("index.html","text/html"), "/app.js":("app.js","text/javascript"), "/style.css":("style.css","text/css")}[path.path]
                    self.send(200, (ASSETS/name).read_bytes(), mime+"; charset=utf-8"); return
                if path.path == "/api/reports":
                    self.result(200, inspector.catalog()); return
                if path.path in ("/api/day", "/api/trade"):
                    report, day = int(q["report"][0]), q["day"][0]
                    data = inspector.day(report, day) if path.path == "/api/day" else inspector.trade(report, day, int(q["index"][0]))
                    self.result(200, data); return
                self.result(404, {"error":"not found"})
            except (ValueError, KeyError, IndexError, OSError, ArithmeticError) as exc:
                self.result(400, {"error":str(exc)})
    return Handler


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True, help="Binance archive root")
    p.add_argument("--report", action="append", required=True, help="Replay JSON; repeat for multiple reports")
    p.add_argument("--port", type=int, default=8766)
    a = p.parse_args()
    try:
        inspector = Inspector(a.root, a.report)
        with HTTPServer(("127.0.0.1", a.port), handler(inspector)) as server:
            print(f"Replay inspector: http://127.0.0.1:{a.port} (local, read-only)", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError, KeyError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
