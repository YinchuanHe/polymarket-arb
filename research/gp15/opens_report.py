"""What a taker pays at the start of a 15-minute Bitcoin market, from WORKDIR/opens.json.

    python research/gp15/opens_report.py WORKDIR
"""
import json
import sys
from pathlib import Path

import numpy as np

FEE = 0.05  # fee per share = FEE * p * (1 - p), taker only


def cost(p):
    return p + FEE * p * (1 - p)


def main():
    markets = json.loads((Path(sys.argv[1]) / "opens.json").read_text())
    print(f"{len(markets)} markets, median volume ${np.median([m['volume'] for m in markets]):,.0f}, Up won {np.mean([m['up'] for m in markets]):.3f}")
    print("\nTaker trades by seconds from the start: dollars per market, price paid for the side bought (before fee), and what one share")
    print("of the side bought was worth at the end. 'edge' is worth minus price minus fee, per share.")
    print(f"{'window':>12} {'$/mkt':>8} {'trades':>7} {'price':>7} {'worth':>7} {'edge':>8} {'|Up-0.5|':>9}")
    for lo, hi in ((-60, 0), (0, 5), (5, 15), (15, 30), (30, 60), (60, 180), (180, 500), (500, 660), (660, 900)):
        dollars, n, paid, worth, fee, away = 0.0, 0, 0.0, 0.0, 0.0, []
        for m in markets:
            for dt, long_up, up_price, usd in m["trades"]:
                if lo <= dt < hi and 0.01 < up_price < 0.99:
                    p = up_price if long_up else 1 - up_price
                    shares = usd / p
                    dollars += usd
                    n += 1
                    paid += usd
                    fee += shares * FEE * p * (1 - p)
                    worth += shares * (m["up"] == bool(long_up))
                    away.append(abs(up_price - 0.5))
        shares = paid and sum(usd / (up if long_up else 1 - up) for m in markets for dt, long_up, up, usd in m["trades"]
                              if lo <= dt < hi and 0.01 < up < 0.99)
        print(f"{f'{lo}..{hi}s':>12} {dollars / len(markets):>8,.0f} {n / len(markets):>7.1f} {paid / shares:>7.3f} {worth / shares:>7.3f} "
              f"{(worth - paid - fee) / shares:>+8.4f} {np.median(away):>9.3f}")
    print("\nThe first taker buy of each side at or after the start (the price a signal known at the start would pay):")
    for wait in (0, 2, 5, 10):
        ups, downs, both = [], [], []
        for m in markets:
            u = next((p for dt, long_up, p, usd in m["trades"] if dt >= wait and long_up), None)
            d = next((1 - p for dt, long_up, p, usd in m["trades"] if dt >= wait and not long_up), None)
            if u and d:
                ups.append(u), downs.append(d), both.append(cost(u) + cost(d))
        print(f"  from +{wait:>2}s: Up {np.mean(ups):.3f}, Down {np.mean(downs):.3f}; one of each with fees costs {np.mean(both):.4f} "
              f"-> break-even hit rate {np.mean(both) / 2:.3%}; |first Up price - 0.5| median {np.median(np.abs(np.array(ups) - 0.5)):.3f}, "
              f"90th pct {np.percentile(np.abs(np.array(ups) - 0.5), 90):.3f}")
    print("\nDoes the price at the start already lean the right way? Last Up price in the minute before the start:")
    rows = [(next((p for dt, lu, p, usd in reversed(m["trades"]) if dt < 0), None), m["up"]) for m in markets]
    rows = [(p, up) for p, up in rows if p is not None]
    p, up = np.array([r[0] for r in rows]), np.array([r[1] for r in rows], float)
    for lo, hi in ((0, 0.49), (0.49, 0.497), (0.497, 0.503), (0.503, 0.51), (0.51, 1)):
        k = (p >= lo) & (p < hi)
        print(f"  price {lo:.3f}..{hi:.3f}: {k.sum():>4} markets, Up won {up[k].mean() if k.sum() else float('nan'):.3f}")


if __name__ == "__main__":
    main()
