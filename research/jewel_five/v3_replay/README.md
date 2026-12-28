# JEWELS V3 Replay Lab

Independent historical research dashboard, not a copy of another charting
product. No external JS dependencies and no broker/live-order API. The
existing JEWELS server is not modified. The viewer consumes one immutable
JSON bundle per month; generated results remain local or in Actions artifacts.

## Windows
From the repository root:

    .\run_v3_replay.ps1 -Month 2026-11

Use `-Month all` to prepare all five months, or `-SkipGenerate` to reuse
existing bundles. Downloads use the existing checksum-verified Binance curl
workflow. The launcher binds only to localhost (port 8765). To use existing
local archives instead, run the cross-platform commands below.

## Cross-platform
Install numpy/pandas, then:

    python research/jewel_five/v3_replay/run.py --data binance-nov2026 --month 2026-11 --out research/jewel_five/v3_replay/results
    python -m http.server 8765 --bind 127.0.0.1 --directory research/jewel_five/v3_replay

Open http://127.0.0.1:8765/dashboard/index.html?data=../results/2026-11.json
or use Open replay data to select a generated JSON. Other months can be
selected from the dashboard's month selector when their bundles exist.
Use date/time jump (UTC), play/pause, arrows/step, next event, zoom and
1/5/15/60-minute aggregation. Replay advances completed M1 bars; the final
higher timeframe candle is partial until its interval has closed.
Draw horizontal levels or two-point trendlines; use Undo or Save drawings.
Drawing storage is browser-local per symbol/month, hidden when rewinding
before creation. Event list and equity metrics reveal only events at or
before replay time. The JSON contains the full historical record, so this
is UI-level hindsight protection, not a security boundary.

## Frozen initial V3 hypothesis
- Previous calendar day, completed Asian session, or completed hourly
  high/low (priority in that order). Sweep at least 0.1 points and reclaim
  with same candle close; capture wick anchor.
- Within 15 minutes, directional candle body > 0.8 prior ATR20 and close
  beyond prior confirmed pivot plus prior five-minute extreme.
- Within another 10 minutes, retest displacement body midpoint and close
  directionally beyond it without breaching anchor. Primary requires
  50–58% directional taker volume over the trailing five closed bars;
  comparator uses no flow gate. No tuning or selected market regime.
- Enter next observed open only within five favorable points of swept wick;
  same existing weekday London/overlap windows, one position, fixed 5-point
  stop, 70% at +5, 30% at +10 or fee-aware CTC, max 60 min.
- Event stages documented in each replay: sweep, structure, confirm,
  flow_reject, cancel, blocked, entry, tp1, exit. Stop/target results use
  raw trade sequence, while the chart reveals them at M1 bar close. No
  intraminute visual playback or exact intraminute timestamp.
- November fold boundaries preserved; all July-November data already
  examined in previous research. No independent validation, no live
  promotion. Assumed Delta fee 1.18 bps/side; no actual Delta fills,
  queue/spread/funding/latency/impact.

## Tests
    python -m unittest discover -s research/jewel_five/v3_replay -p 'test_*.py'
    node --check research/jewel_five/v3_replay/dashboard/app.js

Optional real-browser test (requires Playwright Chromium):

    python -m pip install playwright
    python -m playwright install chromium
    python research/jewel_five/v3_replay/smoke_dashboard.py --bundle research/jewel_five/v3_replay/results/2026-11.json

Actions generates all five months, exports replay bundles as artifacts and
runs the browser smoke test against November.
