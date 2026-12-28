# Frozen combined V2: loss forensics

Replays the unchanged combined V2 (session and direct anchor gates; 5-point
hard stop; 70% at +5, 30% at +10 or fee-aware CTC) on September–November 2026.
The November partitions, UTC weekday rules, fee assumption of 1.18 bps per
side and 60-minute maximum hold remain unchanged. The totals must reproduce
the published control to 0.005 points.

Run after downloading checksum-verified archives into MONTH directories:

    python -m unittest discover -s research/jewel_five/v2_forensics -p 'test_*.py'
    python research/jewel_five/v2_forensics/run.py --data-root binance-data --out forensic-results

The existing v2_combined/download_inputs.py downloads each month; the new
GitHub workflow executes both steps and uploads trade_context.csv and
summary.json. M15 EMA50 and H1 EMA8 are based on completed candles. Sweep
depth, age, displacement, prior ATR, directional five-minute taker buy/sell
ratio and opposing 60-minute level are available as of the signal or entry.
The entry context never uses future outcome fields. For initial stop exits,
raw trade IDs establish the first stop crossing, MFE/MAE through that print,
and subsequent recovery to entry or +5 within the original horizon. The
post-stop path is hindsight, not an executable return or an argument for
widening stops.

Group comparisons are descriptive, not alternative schedule replays. No
thresholds are optimized, no strategy promoted, and all three months were
already inspected. Any hypothesis requires a new raw replay on untouched
data with realistic exchange costs and execution assumptions.
