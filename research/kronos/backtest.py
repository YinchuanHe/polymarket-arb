"""Trial 30: bets on Kronos's view of the next bar. See PLAN.txt.

    python research/kronos/backtest.py WORKDIR

Needs kronos_<series>.npz (predict.py) and set_<series>.npz (first_seconds/build.py) for btc5 and btc15.
"""
import sys
from pathlib import Path

import numpy as np

DAY, SET_DAYS = 86400, 30


def clustered(profit, day):
    """Mean, t clustered by day, and the mean in each half of the days."""
    n, mean = len(profit), profit.mean()
    days = np.unique(day)
    sums = np.array([(profit[day == d] - mean).sum() for d in days])
    t = mean * n / np.sqrt((sums ** 2).sum() * len(days) / (len(days) - 1))
    middle = days[len(days) // 2]
    return mean, t, profit[day < middle].mean(), profit[day >= middle].mean()


def cost(price, rate):
    return price + rate * price * (1 - price)


def report(label, go_up, go_down, known, days):
    up, rate, price_up, price_down, day = known
    k = (go_up & np.isfinite(price_up)) | (go_down & np.isfinite(price_down))
    side_up = go_up[k]
    won = np.where(side_up, up[k], 1 - up[k])
    price = np.where(side_up, price_up[k], price_down[k])
    profit = won - cost(price, rate[k])
    if k.sum() < 20:
        print(f"  {label}: {k.sum()} bets")
        return False
    mean, t, first, second = clustered(profit, day[k])
    at5 = (won - cost(price, 0.05)).mean()
    print(f"  {label}: {k.sum()} bets ({k.sum() / days:.0f} a day), {side_up.mean():.0%} of them Up, won {won.mean():.2%} at a price of {price.mean():.3f}: "
          f"profit a share {mean:+.4f} (t {t:+.1f} by day), halves {first:+.4f} {second:+.4f}; at the 0.05 rate {at5:+.4f}")
    return mean > 0 and t >= 3 and first > 0 and second > 0


def main():
    work = Path(sys.argv[1])
    passed = False
    for series, label in (("btc5", "5-minute"), ("btc15", "15-minute")):
        view, known = np.load(work / f"kronos_{series}.npz"), np.load(work / f"set_{series}.npz")
        start, s, done = view["start"], view["s_open"], np.isfinite(view["s_open"])
        assert (start == known["start"]).all()
        cut = start[0] + SET_DAYS * DAY
        early, late = done & (start < cut), done & (start >= cut)
        low, middle, high = np.percentile(s[early], [10, 50, 90])
        up, bar_up = known["up"].astype(float), view["bar_up"].astype(float)
        days = (start[late][-1] - start[late][0]) / DAY
        print(f"\n{label} Bitcoin: {done.sum()} of {len(start)} markets have a view; cut-offs from the first {SET_DAYS} days ({early.sum()} markets): "
              f"s at or below {low:.3f}, median {middle:.3f}, at or above {high:.3f}; tested on {late.sum()} markets over {days:.0f} days")
        print(f"  share of paths closing above their own open: mean {s[done].mean():.3f}; above the last real close: mean {view['s_last'][done].mean():.3f}; "
              f"markets that resolved Up {up[done].mean():.1%}, Binance bars that closed up {bar_up[done].mean():.1%}")
        for name, pick_up, pick_down in (("every market, by the median", s > middle, s < middle), ("the two tails", s >= high, s <= low)):
            k = late & (pick_up | pick_down)
            said_up = pick_up[k].astype(float)
            print(f"  {name}: the side Kronos favours matched the next Binance bar {(said_up == bar_up[k]).mean():.1%} and Polymarket's outcome {(said_up == up[k]).mean():.1%} of {k.sum()} times")
        rows = (up[late], known["rate"][late], known["price_up"][late], known["price_down"][late], start[late] // DAY)
        passed |= report("Rule A, the two tails", (s >= high)[late], (s <= low)[late], rows, days)
        report("Rule B, every market", (s > middle)[late], (s < middle)[late], rows, days)
        print(f"  correlation with the next Binance bar closing up: s {np.corrcoef(s[late], bar_up[late])[0, 1]:+.3f}, "
              f"the mean predicted move {np.corrcoef(view['move'][late], bar_up[late])[0, 1]:+.3f}")
    print(f"\nVerdict (rule A on either series): {'PASS' if passed else 'FAIL'}")


if __name__ == "__main__":
    main()
