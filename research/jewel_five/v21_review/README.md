# Frozen V2.1 A review

The 58% directional five-minute taker-volume ceiling, entry anchors, UTC
weekday/session rules, 5-point stop, 70% partial at +5, remaining 30% at +10 or
fee-aware CTC, 60-minute horizon and 1.18 bps assumed fee per side remain
unchanged. July 2026 was selected before reading results as an earlier
historical transfer month. August–November are previously inspected.

Audit:
- Reproduce V2 control and V2.1 A for every month (prior totals enforced).
- Exact raw first-stop path, favorable excursion before stop, hypothetical
  subsequent recovery within original 60-minute horizon, never widen stop.
- Distinguish filter rejection while scheduler free/busy and eligible setups
  blocked by scheduler. Replay every otherwise eligible entry as an
  independent counterfactual. These overlap, and are not a realizable equity
  curve. Compare actual control omissions and new entries separately.
- Descriptive regimes use prior 60-minute price efficiency (absolute net
  movement divided by total absolute movement, 0.25 boundary) and ATR above
  or below its preceding 24-hour median (minimum 1440 completed bars),
  plus prior forensic context groups. No filter optimized or promoted.

Run a month:

    python research/jewel_five/v21_review/download_inputs.py --out binance-data --month 2026-07
    python research/jewel_five/v21_review/run.py --data binance-data --month 2026-07 --out review-results

Run all months into a common results directory, then:

    python research/jewel_five/v21_review/run.py --aggregate --out review-results

The GitHub workflow runs a five-month matrix then combines the CSV artifacts.
Raw Binance prints are not actual Delta execution; funding, spread, impact,
queue and latency are not modeled. July is earlier historical transfer, not
a prospective test. No live orders.
