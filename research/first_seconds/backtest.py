"""Trial 26: bets where the model's chance exceeds the price paid. See PLAN.txt.

    python research/first_seconds/backtest.py WORKDIR SET     # e.g. set_btc5.npz
"""
import sys
from pathlib import Path

import lightgbm as lgb
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from build import NAMES  # noqa: E402

DAY, FIT_DAYS, MARGIN = 86400, 70, 0.03


def clustered(profit, day):
    n, mean = len(profit), profit.mean()
    days = np.unique(day)
    sums = np.array([(profit[day == d] - mean).sum() for d in days])
    t = mean * n / np.sqrt((sums ** 2).sum() * len(days) / (len(days) - 1))
    middle = days[len(days) // 2]
    return mean, t, profit[day < middle].mean(), profit[day >= middle].mean()


def auc(score, up):
    order = np.argsort(score)
    rank = np.empty(len(score))
    rank[order] = np.arange(1, len(score) + 1)
    pos = up == 1
    return (rank[pos].sum() - pos.sum() * (pos.sum() + 1) / 2) / (pos.sum() * (~pos).sum())


def bets(chance, d, margin, rate=None):
    """day, profit, won, cost of each bet at the given margin; rate overrides each market's fee rate."""
    r = d["rate"] if rate is None else rate
    cost_up = d["price_up"] + r * d["price_up"] * (1 - d["price_up"])
    cost_down = d["price_down"] + r * d["price_down"] * (1 - d["price_down"])
    edge_up = np.nan_to_num(chance - cost_up, nan=-9)
    edge_down = np.nan_to_num((1 - chance) - cost_down, nan=-9)
    go_up = (edge_up >= margin) & (edge_up >= edge_down)
    go_down = (edge_down >= margin) & ~go_up
    won = np.where(go_up, d["up"], 1 - d["up"])
    cost = np.where(go_up, cost_up, cost_down)
    k = go_up | go_down
    return d["start"][k] // DAY, (won - cost)[k], won[k], cost[k]


def main():
    work = Path(sys.argv[1])
    d = dict(np.load(work / sys.argv[2]))
    fit = d["start"] < d["start"][0] + FIT_DAYS * DAY
    model = lgb.LGBMClassifier(n_estimators=300, learning_rate=0.03, num_leaves=16, min_child_samples=200,
                               subsample=0.7, subsample_freq=1, colsample_bytree=0.7, verbose=-1, random_state=1)
    model.fit(d["x"][fit], d["up"][fit])
    test = {k: v[~fit] for k, v in d.items()}
    chance = model.predict_proba(test["x"])[:, 1]
    up = test["up"]
    days = (test["start"][-1] - test["start"][0]) / DAY
    print(f"{sys.argv[2]}: fitted on {fit.sum()} markets, tested on {len(up)} over {days:.0f} days from {np.datetime64(int(test['start'][0]), 's')}")
    before = test["x"][:, NAMES.index("pm_before")]
    known = np.isfinite(before)
    lead = test["x"][:, NAMES.index("z")]
    print(f"Calling the outcome (1.0 perfect, 0.5 a coin): the price before the start {auc(before[known], up[known]):.3f}, "
          f"the price against the last minute's mean alone {auc(lead, up):.3f}, the model {auc(chance, up):.3f}")
    both = np.isfinite(test["price_up"]) & np.isfinite(test["price_down"])
    print(f"Right side called: price before the start {((before[known] > 0.5) == up[known]).mean():.2%}, model {((chance > 0.5) == up).mean():.2%}. "
          f"Both sides bought in the entry seconds in {both.mean():.1%} of markets; there a share of each costs "
          f"{(test['price_up'] + test['price_down'])[both].mean():.3f} before fees. Takers trade a median ${np.median(test['usd']):,.0f} in those seconds")
    top = sorted(zip(model.feature_importances_, NAMES), reverse=True)[:6]
    print("Inputs the model leans on most:", ", ".join(f"{name} ({int(v)})" for v, name in top))
    verdict = None
    for margin in (0.0, MARGIN, 0.05):
        day, profit, won, cost = bets(chance, test, margin)
        if len(profit) < 20:
            print(f"margin {margin:.2f}: {len(profit)} bets")
            continue
        mean, t, first, second = clustered(profit, day)
        at5 = bets(chance, test, margin, rate=0.05)[1]
        late = day >= 20778  # 2026-11-21, the first whole day at Bitcoin's 0.05 rate
        print(f"margin {margin:.2f}: {len(profit)} bets ({len(profit) / days:.0f} a day), won {won.mean():.2%} at a cost of {cost.mean():.3f}: "
              f"profit a share {mean:+.4f} (t {t:+.1f} by day), halves {first:+.4f} {second:+.4f}; "
              f"at the 0.05 rate {at5.mean():+.4f} on {len(at5)} bets; since 2026-11-21 {profit[late].mean() if late.any() else float('nan'):+.4f} on {late.sum()}")
        if margin == MARGIN:
            verdict = mean > 0 and t >= 3 and first > 0 and second > 0
    print(f"Verdict at a margin of {MARGIN}: {'PASS' if verdict else 'FAIL'}")


if __name__ == "__main__":
    main()
