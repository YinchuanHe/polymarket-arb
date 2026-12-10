"""Screen report: did buying in the last 90 seconds of 5-minute markets pay? Usage: updown_last_report.py FILE"""
import json
import sys

import numpy as np

markets = json.load(open(sys.argv[1]))
rows = []  # market, seconds left, cost of the side bought, won, fee, dollars
for i, m in enumerate(markets):
    for left, long_up, up_price, usd in m["trades"]:
        cost = up_price if long_up else 1 - up_price
        if 0.01 < cost < 0.995:
            rows.append((i, left, cost, float(bool(long_up) == m["up"]), (m["rate"] or 0) * cost * (1 - cost), usd))
r = np.array(rows)
print(f"{len(markets)} markets, {np.datetime64(markets[0]['start'], 's')} to {np.datetime64(markets[-1]['start'], 's')}; "
      f"{len(r)} taker trades worth ${r[:, 5].sum():,.0f} from 90 seconds before the end; fee rates {sorted({m['rate'] for m in markets})}")
gap = np.array([abs(m["final"] / m["beat"] - 1) for m in markets if m["beat"] and m["final"]])
print(f"final price against the reference: median {np.median(gap):.3%} apart, under 0.01% in {np.mean(gap < 1e-4):.1%} of markets")
TIME = [(90, 60), (60, 30), (30, 15), (15, 5), (5, 0), (0, -60)]
COST = [(0.01, 0.2), (0.2, 0.5), (0.5, 0.8), (0.8, 0.9), (0.9, 0.95), (0.95, 0.98), (0.98, 0.995)]
print("rows: the price paid for the side bought; columns: seconds left when the trade was stamped (the stamp is 1 to 2 seconds late).")
print("each cell: trades, markets, dollars, share that won, profit in cents a share after the fee (t by market)")
for lo, hi in COST:
    cells = []
    for late, early in TIME:
        k = (r[:, 2] >= lo) & (r[:, 2] < hi) & (r[:, 1] <= late) & (r[:, 1] > early)
        if k.sum() < 30:
            cells.append(f"{int(k.sum())} trades")
            continue
        profit, ids = r[k, 3] - r[k, 2] - r[k, 4], r[k, 0]
        sums = np.array([(profit[ids == j] - profit.mean()).sum() for j in np.unique(ids)])
        t = profit.sum() / np.sqrt((sums ** 2).sum()) if (sums ** 2).sum() else 0
        cells.append(f"{int(k.sum())}/{len(sums)} ${r[k, 5].sum():,.0f} won {r[k, 3].mean():.1%} {100 * profit.mean():+.2f}c (t {t:+.1f})")
    print(f" {lo:.2f}-{hi:.3f}: " + " | ".join(f"{a}-{b}s: {c}" for (a, b), c in zip(TIME, cells)))
