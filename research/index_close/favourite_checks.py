"""Checks made after trial 40's result (not the test): is the price there for a second buyer, how many dollars
trade at it, and when. Usage: favourite_checks.py OUTDIR   (OUTDIR as favourite.py left it)"""
import collections
import json
import statistics
import sys

sys.argv = [sys.argv[0], sys.argv[1], ""]  # favourite.py reads its arguments on import
import favourite as F  # noqa: E402

OUT = sys.argv[1]


def rows():
    """For each kept market with a bet: day, close time, market, the qualifying buys in the window, and the buys before it."""
    for m in json.load(open(OUT + "/markets.json")):
        e = F.end_ny(m)
        d = e.strftime("%Y-%m-%d")
        if d >= F.BEFORE or e.strftime("%H:%M") != "16:00" or d in F.HALF_DAYS or sorted(m["px"]) != ["0", "1"]:
            continue
        close = int(e.timestamp())
        trades = sorted(json.load(open(f"{OUT}/trades/{m['cond']}.json")), key=lambda r: r[0])
        buys = [(t, i, p, size) for t, i, side, p, size in trades if side == "BUY" and close - 600 <= t < close and 0.50 < p <= 0.90]
        last_before = [(i, p) for t, i, side, p, size in trades if side == "BUY" and t < close - 600]
        if buys:
            yield d, close, m, buys, None, last_before


def profit(m, i, p):
    return (m["px"][i] == "1") - p - F.RATE * p * (1 - p)


def show(name, bets, days):
    """bets: (day, profit in dollars a share, weight). Mean in cents weighted by weight, t clustered by day."""
    if not bets:
        return print(f"{name:<58} none")
    w = sum(b[2] for b in bets)
    mean = sum(b[1] * b[2] for b in bets) / w
    by = collections.defaultdict(float)
    for d, x, wt in bets:
        by[d] += (x - mean) * wt
    nd = len(by)
    t = mean * w / (nd / (nd - 1) * sum(v * v for v in by.values())) ** .5
    first = set(days[:len(days) // 2])
    h = [[b for b in bets if (b[0] in first) == k] for k in (True, False)]
    hm = [sum(b[1] * b[2] for b in x) / sum(b[2] for b in x) * 100 if x else float("nan") for x in h]
    print(f"{name:<58}{len(bets):>6}{nd:>5}{mean * 100:>+8.2f}{t:>7.2f}{hm[0]:>+8.2f}{hm[1]:>+8.2f}")


def main():
    data = list(rows())
    days = sorted({d for d, *_ in data})
    print(f"{len(data)} markets with a bet on {len(days)} days. Columns: bets, days, cents a share at fee 0.05, t by day, halves.")
    first = [(d, profit(m, b[0][1], b[0][2]), 1) for d, c, m, b, _, _ in data]
    show("the bet (first buy at 0.50 to 0.90)", first, days)
    for gap in (2, 5, 15, 60):
        nxt = []
        for d, c, m, b, _, _ in data:
            later = [x for x in b if x[0] >= b[0][0] + gap and x[1] == b[0][1]]
            if later:
                nxt.append((d, profit(m, later[0][1], later[0][2]), 1))
        show(f"next buy of the same side {gap}+ seconds later, same limits", nxt, days)
    every = [(d, profit(m, i, p), p * size) for d, c, m, b, _, _ in data for t, i, p, size in b]
    show("every buy in the window at 0.50 to 0.90, by dollars", every, days)
    capped, gain = [], 0.0
    for d, c, m, b, _, _ in data:
        left = 100.0
        for t, i, p, size in b:
            if i != b[0][1] or left <= 0:
                continue
            usd = min(left, p * size)
            capped.append((d, profit(m, i, p), usd))
            gain += usd / p * profit(m, i, p)
            left -= usd
    show("following every buy of the bet's side up to $100 a market", capped, days)
    print(f"   that is ${sum(x[2] for x in capped) / len(days):.0f} a day put on and ${gain / len(days):.2f} a day made,"
          f" on the {len(days)} days with a bet")
    for lo, hi in ((600, 300), (300, 120), (120, 30), (30, 0)):
        show(f"the bet, when stamped {hi} to {lo} seconds before the close", [(d, profit(m, b[0][1], b[0][2]), 1) for d, c, m, b, _, _ in data if hi < c - b[0][0] <= lo], days)
    jump, flat = [], []
    for d, c, m, b, _, lb in data:
        prev = [p for i, p in lb if i == b[0][1]]
        if not prev:
            continue
        (jump if b[0][2] <= prev[-1] - 0.05 else flat).append((d, profit(m, b[0][1], b[0][2]), 1))
    show("the bet, bought 5c or more under that side's last buy before the window", jump, days)
    show("the bet, otherwise", flat, days)
    print("median dollars of the bet's fill:", round(statistics.median(b[0][2] * b[0][3] for _, _, _, b, _, _ in data)),
          "; median dollars of all buys of that side in the window at the limits:",
          round(statistics.median(sum(p * s for t, i, p, s in b if i == b[0][1]) for _, _, _, b, _, _ in data)))


if __name__ == "__main__":
    main()
