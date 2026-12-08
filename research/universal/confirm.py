"""Trial 35: trial 34's rule L30 on earlier years and on other coins. Plan in PLAN_CONFIRM.txt.

    python research/universal/confirm.py WORKDIR      # pulls daily prices into WORKDIR; needs trial 34's bars there
"""
import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from backtest import DAY, FIRST, LAST, SETS, daily, marks, mixes, months, run, splits

API = "https://data-api.binance.vision/api/v3/klines?symbol={}USDT&interval=1d&startTime={}&limit=1000"
EARLY = int(datetime(2018, 1, 1, tzinfo=timezone.utc).timestamp())
CELLS = [("A", ("BTC", "ETH", "BNB"), EARLY, FIRST),            # FIRST is also the day after 2021-12-31
         ("B", ("XRP", "DOGE", "ADA", "LTC"), FIRST, LAST)]
RATES = [0.001, 0.0025, 0.005]


def pull(work, coin, first, last):
    """The 00:00 UTC open of every day from `first` to `last`, from Binance; kept in WORKDIR."""
    saved = work / f"daily_{coin}_{first}_{last}.npy"
    if saved.exists():
        return np.load(saved)
    opens, at = {}, first
    while at <= last:
        with urllib.request.urlopen(API.format(coin, at * 1000), timeout=30) as reply:
            rows = json.load(reply)
        if not rows:
            break
        opens.update((row[0] // 1000, float(row[1])) for row in rows)
        at = rows[-1][0] // 1000 + DAY
    days = np.arange(first, last + 1, DAY)
    missing = [d for d in days if d not in opens]
    if missing:
        raise SystemExit(f"{coin}: {len(missing)} days missing from {datetime.fromtimestamp(missing[0], timezone.utc):%Y-%m-%d}")
    price = np.array([opens[d] for d in days])
    np.save(saved, price)
    return price


def gap_of(price, names, first, rate):
    """The rule's path, the equal split's, and the rule's monthly growth minus the equal split's."""
    moves = np.column_stack([price[c][1:] / price[c][:-1] for c in names] + [np.ones(len(price[names[0]]) - 1)])
    cands = splits(len(names) + 1)
    back = np.maximum(np.arange(len(moves)) - 30, 0)
    mix = mixes("L30", cands, moves @ cands.T, back)
    rule, cost = run(mix, moves, rate)
    equal, _ = run(np.full_like(moves, 1 / moves.shape[1]), moves, rate)
    return rule, equal, months(rule, first) - months(equal, first), cost, mix


def test(gap):
    half = len(gap) // 2
    return gap.mean(), gap.mean() / (gap.std(ddof=1) / np.sqrt(len(gap))), gap[:half].mean(), gap[half:].mean()


def years(path, first):
    at, stamp = marks(path, first, "Y")
    return ", ".join(f"{stamp[a]} {path[b] / path[a] - 1:+.0%}" for a, b in zip(at[:-1], at[1:]))


def main():
    work = Path(sys.argv[1])
    old = {c: daily(work, c) for c in SETS[-1]}
    seen = gap_of(old, SETS[-1], FIRST, RATES[0])[2]
    print(f"Trial 34 again, four coins 2022 to 2026 at 0.1%: against the equal split a month {test(seen)[0]:+.2%} (t {test(seen)[1]:+.1f})")
    verdict = None
    for label, names, first, last in CELLS:
        price = {c: pull(work, c, first, last) for c in names + (("BTC",) if "BTC" not in names else ())}
        days = len(price[names[0]]) - 1
        print(f"{label}. {' + '.join(names)} + cash, {datetime.fromtimestamp(first, timezone.utc):%Y-%m-%d} to "
              f"{datetime.fromtimestamp(last, timezone.utc):%Y-%m-%d} (the last price), {days} days")
        for rate in RATES:
            rule, equal, gap, cost, mix = gap_of(price, names, first, rate)
            by_month = months(rule, first)
            mean, t, a, b = test(gap)
            print(f"  cost {rate:.2%} a trade: $1,000 ends at ${rule[-1]:,.0f} (equal split ${equal[-1]:,.0f}); a month "
                  f"{np.exp(by_month.mean()) - 1:+.1%}; worst fall {(1 - rule / np.maximum.accumulate(rule)).max():.0%}; "
                  f"cost ${cost:,.0f}; against the equal split a month {mean:+.2%} (t {t:+.1f}), halves {a:+.2%} {b:+.2%}")
            if rate == RATES[0]:
                print(f"    by year: {years(rule, first)}")
                print(f"    equal split by year: {years(equal, first)}")
                print(f"    holding BTC: $1,000 ends at ${1000 * price['BTC'][-1] / price['BTC'][0]:,.0f}; "
                      f"days in cash {np.mean(mix[:, -1] > 0.999):.0%}; days the mix changed {int((np.abs(np.diff(mix, axis=0)).sum(1) > 1e-9).sum())}")
                if label == "A":
                    both = np.r_[gap, seen]
                    verdict = (mean, t, a, b, test(both)[1], len(both))
    mean, t, a, b, pooled, n = verdict
    passed = mean > 0 and t >= 2 and a > 0 and b > 0 and pooled >= 3
    print(f"Trial 35: {'PASS' if passed else 'FAIL'} (A: {mean:+.2%} a month against the equal split, t {t:+.1f}, "
          f"halves {a:+.2%} {b:+.2%}; with trial 34's months, {n} in all, t {pooled:+.1f})")


if __name__ == "__main__":
    main()
