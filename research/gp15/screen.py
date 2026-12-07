"""Screen: how much do the 31 features say about the next 15-minute bar? Uses bars before 2025 only.

    python research/gp15/screen.py WORKDIR

1. Each feature alone: its sign is chosen on 2022-2023, then the top and bottom 3% (cut-offs from 2022-2023) are bet in 2024.
2. A boosted-tree model on all 31, refitted every quarter on the trailing two years, betting its top and bottom 3% in 2023-2024.
Bets are the video's: $5, +$4.75 on a win, -$5 on a loss, so 51.28% of bets must win.
"""
import calendar
import sys
from pathlib import Path

import lightgbm as lgb
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import features  # noqa: E402

WIN, LOSE = 4.75, 5.0
ts = lambda y, m=1: calendar.timegm((y, m, 1, 0, 0, 0))  # noqa: E731


def bets(score, up, low, high):
    """Win flags of the bets taken: long above high, short below low."""
    long, short = score > high, score < low
    return np.concatenate([up[long] == 1, up[short] == 0])


def line(wins):
    n = len(wins)
    if not n:
        return "no bets"
    rate = wins.mean()
    pnl = np.where(wins, WIN, -LOSE)
    return f"{n:>6} bets, {rate:.2%} won, ${pnl.mean():+.3f} a bet (t {pnl.mean() / pnl.std() * np.sqrt(n):+.1f})"


def main():
    work = Path(sys.argv[1])
    t, x, up = features.build(np.load(work / "bars_BTCUSDT.npy"))
    keep = t < ts(2025)
    t, x, up = t[keep], x[keep], up[keep]
    print(f"BTC bars before 2025: {len(t)}, next bar up {up.mean():.3%}")
    fit, test = t < ts(2024), t >= ts(2024)
    print("\n1. One feature at a time (sign and cut-offs from 2022-2023, bets in 2024):")
    rows = []
    for j, name in enumerate(features.NAMES):
        low, high = np.quantile(x[fit, j], [0.03, 0.97])
        inside = bets(x[fit, j], up[fit], low, high)
        sign = 1 if inside.mean() >= 0.5 else -1
        out = bets(sign * x[test, j], up[test], *sorted((sign * low, sign * high)))
        rows.append((out.mean(), name, inside.mean(), out))
    for rate, name, inside, out in sorted(rows, reverse=True):
        print(f"  {name:>9}: 2022-23 {inside:.2%} -> 2024 {line(out)}")
    print(f"  features above 51.28% in 2024: {sum(r[0] > 0.5128 for r in rows)} of {len(rows)}")
    print("\n2. Boosted trees on all 31, refit each quarter on the trailing two years, bets in the following quarter:")
    wins = []
    for year in (2023, 2024):
        for month in (1, 4, 7, 10):
            start, end = ts(year, month), ts(year + (month == 10), (month + 3) % 12 or 12) if month != 10 else ts(year + 1)
            train, ahead = (t >= start - 730 * 86400) & (t < start), (t >= start) & (t < end)
            model = lgb.LGBMClassifier(n_estimators=200, learning_rate=0.02, num_leaves=8, min_child_samples=400,
                                       subsample=0.7, subsample_freq=1, colsample_bytree=0.7, verbose=-1, random_state=1)
            model.fit(x[train], up[train])
            low, high = np.quantile(model.predict_proba(x[train])[:, 1], [0.03, 0.97])
            got = bets(model.predict_proba(x[ahead])[:, 1], up[ahead], low, high)
            wins.append(got)
            print(f"  {year}-{month:02d}: {line(got)}")
    print(f"  all: {line(np.concatenate(wins))}")


if __name__ == "__main__":
    main()
