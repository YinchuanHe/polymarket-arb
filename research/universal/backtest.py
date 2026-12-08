"""Trial 34: money split over every mix, the winners growing (Cover's universal portfolio). Plan in PLAN.txt.

    python research/universal/backtest.py WORKDIR      # WORKDIR holds bars_<COIN>USDT.npy and set_btc5.npz
"""
import sys
from itertools import combinations
from pathlib import Path

import numpy as np

DAY = 86400
FIRST, LAST = 1640995200, 1796601600   # 2022-01-01 and 2026-12-07, 00:00 UTC
TRADE_COST = 0.001                     # of every dollar of coin bought or sold
SETS = [("BTC",), ("BTC", "ETH"), ("BTC", "ETH", "SOL", "BNB")]
STAKE, FEE = 0.02, 0.05                # part 2: share of its money a candidate stakes a market; today's fee rate
RULES = ["U", "U5", "L", "L30"]


def daily(work, coin):
    """One price a day: the open of the 00:00 UTC bar, or the last close before it."""
    bars = np.load(work / f"bars_{coin}USDT.npy")
    days = np.arange(FIRST, LAST + 1, DAY)
    at = np.searchsorted(bars[:, 0], days)
    exact = bars[np.minimum(at, len(bars) - 1), 0] == days
    return np.where(exact, bars[np.minimum(at, len(bars) - 1), 1], bars[np.maximum(at - 1, 0), 4])


def splits(parts, steps=10):
    """Every way to divide the money over `parts` things in steps of 1/steps."""
    rows = []
    for bars in combinations(range(steps + parts - 1), parts - 1):
        edges = (-1,) + bars + (steps + parts - 1,)
        rows.append([edges[i + 1] - edges[i] - 1 for i in range(parts)])
    return np.array(rows, float) / steps


def weights(rule, score, t, back):
    """Share of the money each candidate holds going into step t. score[t] = its log growth before step t."""
    s = score[t]
    if rule in ("U", "U5"):
        w = np.exp((5 if rule == "U5" else 1) * (s - s.max()))
    else:
        if rule == "L30":
            s = s - score[back[t]]
        w = (s >= s.max() - 1e-12).astype(float)
    return w / w.sum()


def mixes(rule, cands, growth, back):
    """The mix held at each step under a rule. growth[t, c] = what candidate c's money is multiplied by at step t."""
    score = np.vstack([np.zeros(len(cands)), np.cumsum(np.log(growth), axis=0)])
    return np.array([weights(rule, score, t, back) @ cands for t in range(len(growth))])


def run(mix, moves, rate=TRADE_COST):
    """$1,000 following `mix` (rows of shares, cash last) through `moves`, paying `rate` on every coin trade."""
    money, held, cost, path = 1000.0, np.zeros(mix.shape[1]), 0.0, [1000.0]
    held[-1] = 1.0
    for want, move in zip(mix, moves):
        paid = rate * money * np.abs(want[:-1] - held[:-1]).sum()
        cost += paid
        money -= paid
        grown = want * move
        money *= grown.sum()
        held = grown / grown.sum()
        path.append(money)
    return np.array(path), cost


def marks(path, first, unit):
    """Places in a daily path where a calendar month ("M") or year ("Y") begins, and the last place."""
    stamp = (first + DAY * np.arange(len(path))).astype("datetime64[s]").astype(f"datetime64[{unit}]")
    return np.unique(np.r_[0, np.flatnonzero(stamp[1:] != stamp[:-1]) + 1, len(path) - 1]), stamp


def months(path, first=FIRST):
    """Log growth in each calendar month of a daily path that starts at `first`."""
    return np.diff(np.log(path[marks(path, first, "M")[0]]))


def describe(label, path, cost, base=None):
    by_month = months(path)
    rate = np.exp(by_month.mean()) - 1
    fall = (1 - path / np.maximum.accumulate(path)).max()
    text = (f"  {label:<26} $1,000 ends at ${path[-1]:>8,.0f}; a month {rate:+.1%} (${1000 * rate:+,.0f} on $1,000); "
            f"worst fall {fall:.0%}; months at +50% or more: {(np.exp(by_month) - 1 >= 0.5).sum()} of {len(by_month)}; "
            f"cost ${cost:,.0f}")
    verdict = None
    if base is not None:
        gap = by_month - months(base)
        t = gap.mean() / (gap.std(ddof=1) / np.sqrt(len(gap)))
        half = len(gap) // 2
        verdict = (gap.mean(), t, gap[:half].mean(), gap[half:].mean())
        text += f"; against the equal split a month {gap.mean():+.2%} (t {t:+.1f}), halves {gap[:half].mean():+.2%} {gap[half:].mean():+.2%}"
    print(text)
    return verdict


def coins(work):
    print("Part 1. Coins, daily, 2022-01-01 to 2026-12-07, 0.1% of every dollar traded")
    price = {c: daily(work, c) for c in SETS[-1]}
    back = np.maximum(np.arange(len(price["BTC"]) - 1) - 30, 0)
    verdict = None
    for names in SETS:
        moves = np.column_stack([price[c][1:] / price[c][:-1] for c in names] + [np.ones(len(back))])
        cands = splits(len(names) + 1)
        growth = moves @ cands.T
        print(f" {' + '.join(names)} + cash: {len(cands)} candidates, {len(moves)} days")
        equal, cost = run(np.full_like(moves, 1 / moves.shape[1]), moves)
        describe("equal split, daily", equal, cost)
        for i, c in enumerate(names):
            alone = np.zeros_like(moves)
            alone[:, i] = 1
            describe(f"hold {c}", *run(alone, moves))
        best = cands[np.log(growth).sum(axis=0).argmax()]
        describe("best fixed split, hindsight", *run(np.tile(best, (len(moves), 1)), moves))
        print(f"    (that split: {', '.join(f'{n} {b:.0%}' for n, b in zip(names + ('cash',), best))})")
        for rule in RULES:
            mix = mixes(rule, cands, growth, back)
            path, cost = run(mix, moves)
            result = describe(f"rule {rule}", path, cost, equal)
            print(f"    (mix on the last day: {', '.join(f'{n} {b:.0%}' for n, b in zip(names + ('cash',), mix[-1]))})")
            if rule == "U" and names == SETS[-1]:
                verdict = result
    mean, t, first, second = verdict
    print(f" Part 1: {'PASS' if t >= 3 and first > 0 and second > 0 else 'FAIL'} "
          f"(rule U on four coins against the equal split: {mean:+.2%} a month, t {t:+.1f}, halves {first:+.2%} {second:+.2%})")


def clustered(profit, day):
    """Mean, t clustered by day, and the mean in each half of the days."""
    n, mean = len(profit), profit.mean()
    days = np.unique(day)
    sums = np.array([(profit[day == d] - mean).sum() for d in days])
    t = mean * n / np.sqrt((sums ** 2).sum() * len(days) / (len(days) - 1))
    middle = days[len(days) // 2]
    return mean, t, profit[day < middle].mean(), profit[day >= middle].mean()


def markets(work):
    print("Part 2. Five-minute Bitcoin markets, A = Up and B = Down, fee at today's rate")
    data = np.load(work / "set_btc5.npz")
    keep = np.isfinite(data["price_up"]) & np.isfinite(data["price_down"])
    order = np.argsort(data["start"][keep])
    start, up = data["start"][keep][order], data["up"][keep][order]
    paid = [p + FEE * p * (1 - p) for p in (data["price_up"][keep][order], data["price_down"][keep][order])]
    gain = np.column_stack([up / paid[0] - 1, (1 - up) / paid[1] - 1])   # profit per dollar put on Up, on Down
    cands = np.column_stack([np.arange(11) / 10, 1 - np.arange(11) / 10])
    growth = 1 + STAKE * gain @ cands.T
    back = np.searchsorted(start, start - 30 * DAY)
    day = start // DAY
    print(f" {len(start)} markets of {len(keep)} with both prices, {len(np.unique(day))} days; Up won {up.mean():.1%}; "
          f"a share cost {paid[0].mean():.3f} for Up and {paid[1].mean():.3f} for Down with the fee")

    def show(label, share_up):
        profit = share_up * gain[:, 0] + (1 - share_up) * gain[:, 1]
        mean, t, first, second = clustered(profit, day)
        print(f"  {label:<18} profit per dollar staked {mean:+.2%} (t {t:+.1f} by day), halves {first:+.2%} {second:+.2%}; "
              f"share on Up from {np.min(share_up):.0%} to {np.max(share_up):.0%}, {np.mean(share_up):.0%} on average")
        return mean, t, first, second

    show("half on each side", np.full(len(start), 0.5))
    show("all on Up", np.ones(len(start)))
    show("all on Down", np.zeros(len(start)))
    for rule in RULES:
        result = show(f"rule {rule}", mixes(rule, cands, growth, back)[:, 0])
        if rule == "U":
            mean, t, first, second = result
    print(f" Part 2: {'PASS' if mean > 0 and t >= 3 and first > 0 and second > 0 else 'FAIL'} "
          f"(rule U: {mean:+.2%} per dollar staked, t {t:+.1f}, halves {first:+.2%} {second:+.2%})")


def main():
    work = Path(sys.argv[1])
    coins(work)
    print()
    markets(work)


if __name__ == "__main__":
    main()
