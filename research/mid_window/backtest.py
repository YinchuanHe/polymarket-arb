"""Trial 27: buying during the window of 5-minute Bitcoin markets. See PLAN.txt.

    python research/mid_window/backtest.py WORKDIR

Needs seconds.npz (first_seconds/pull_seconds.py), set_btc5.npz (first_seconds/build.py, for the starts and
outcomes of the fitting markets) and opens_btc5_mid.json (gp15/pull_opens.py with ranges around the checkpoints).
"""
import json
import sys
from pathlib import Path

import lightgbm as lgb
import numpy as np

WINDOW, CHECKS, FIT_DAYS, MARGIN, DAY = 300, (60, 120, 180, 240), 70, 0.03, 86400
NAMES = ["lead", "z", "r5", "r15", "r60", "r300", "r900", "s60", "s900", "s3600", "f15", "f60", "f300", "vol_ratio", "hour_sin", "hour_cos"]


def clustered(profit, day):
    """Mean, t clustered by day, and the mean in each half of the days."""
    n, mean = len(profit), profit.mean()
    days = np.unique(day)
    sums = np.array([(profit[day == d] - mean).sum() for d in days])
    t = mean * n / np.sqrt((sums ** 2).sum() * len(days) / (len(days) - 1))
    middle = days[len(days) // 2]
    return mean, t, profit[day < middle].mean(), profit[day >= middle].mean()


def auc(score, up):
    """How well a score ranks the markets that resolved Up above the others: 0.5 a coin, 1.0 perfect."""
    order = np.argsort(score)
    rank = np.empty(len(score))
    rank[order] = np.arange(1, len(score) + 1)
    pos = up == 1
    return (rank[pos].sum() - pos.sum() * (pos.sum() + 1) / 2) / (pos.sum() * (~pos).sum())


class Seconds:
    def __init__(self, path=None, data=None):
        data = np.load(path) if data is None else data
        self.t0, self.close = int(data["t0"]), data["close"]
        step = np.diff(np.log(self.close), prepend=np.log(self.close[0]))
        total = lambda a: np.concatenate([[0.0], np.cumsum(a)])  # noqa: E731
        self.c_close, self.c_sq = total(self.close), total(step ** 2)
        self.c_vol, self.c_buy = total(data["volume"].astype(float)), total(data["buy"].astype(float))

    def usable(self, start):
        i = start - self.t0
        return (i >= 3700) & (i + WINDOW + 60 <= len(self.close))

    def inputs(self, start, check):
        """What is known one second after the checkpoint, for each market start."""
        s = start - self.t0
        i = s + check  # the second that begins at the checkpoint
        span = lambda c, k: c[i + 1] - c[i + 1 - k]  # noqa: E731  sum over the last k seconds
        px = self.close[i]
        lead = np.log(px / ((self.c_close[s] - self.c_close[s - 60]) / 60))
        vol = {k: np.sqrt(span(self.c_sq, k) / k) for k in (60, 900, 3600)}
        left = max(WINDOW - check - 30, 15)  # to the middle of the closing minute
        hour = 2 * np.pi * (start % DAY) / DAY
        columns = ([lead, lead / np.maximum(vol[900] * np.sqrt(left), 1e-9)]
                   + [np.log(px / self.close[i - k]) for k in (5, 15, 60, 300, 900)] + [vol[60], vol[900], vol[3600]]
                   + [(2 * span(self.c_buy, k) - span(self.c_vol, k)) / np.maximum(span(self.c_vol, k), 1e-9) for k in (15, 60, 300)]
                   + [span(self.c_vol, 60) / 60 / np.maximum(span(self.c_vol, 3600) / 3600, 1e-9), np.sin(hour), np.cos(hour)])
        return np.column_stack(columns)


def prices(market, check):
    """Last Up price in the 20 seconds before the checkpoint; first taker buy price of Up and of Down 2 to 10 seconds after it."""
    before = up = down = np.nan
    for dt, long_up, up_price, usd in market["trades"]:
        if check - 20 <= dt < check:
            before = up_price
        elif check + 2 <= dt < check + 10 and 0.01 < up_price < 0.99:
            if long_up and np.isnan(up):
                up = up_price
            if not long_up and np.isnan(down):
                down = 1 - up_price
    return before, up, down


def bets(chance, won_up, price_up, price_down, rate, margin):
    cost_up = price_up + rate * price_up * (1 - price_up)
    cost_down = price_down + rate * price_down * (1 - price_down)
    edge_up = np.nan_to_num(chance - cost_up, nan=-9)
    edge_down = np.nan_to_num((1 - chance) - cost_down, nan=-9)
    go_up = (edge_up >= margin) & (edge_up >= edge_down)
    go_down = (edge_down >= margin) & ~go_up
    k = go_up | go_down
    won = np.where(go_up, won_up, 1 - won_up)
    return k, (won - np.where(go_up, cost_up, cost_down)), won, np.where(go_up, cost_up, cost_down)


def line(label, day, profit, won, cost, days):
    if len(profit) < 20:
        return f"{label}: {len(profit)} bets"
    mean, t, first, second = clustered(profit, day)
    return (f"{label}: {len(profit)} bets ({len(profit) / days:.0f} a day), won {won.mean():.2%} at a cost of {cost.mean():.3f}: "
            f"profit a share {mean:+.4f} (t {t:+.1f} by day), halves {first:+.4f} {second:+.4f}")


def main():
    work = Path(sys.argv[1])
    seconds = Seconds(work / "seconds.npz")
    known = np.load(work / "set_btc5.npz")
    cut = int(known["start"][0]) + FIT_DAYS * DAY
    fit = (known["start"] < cut) & seconds.usable(known["start"])
    fit_start, fit_up = known["start"][fit], known["up"][fit]
    markets = sorted(json.loads((work / "opens_btc5_mid.json").read_text()), key=lambda m: m["start"])
    markets = [m for m in markets if m["start"] >= cut and seconds.usable(np.array(m["start"]))]
    start = np.array([m["start"] for m in markets])
    won_up = np.array([m["up"] for m in markets], float)
    rate = np.array([m["fee"][0] or 0.0 for m in markets])
    day = start // DAY
    days = (start[-1] - start[0]) / DAY
    print(f"fitted on {fit.sum()} markets before {np.datetime64(cut, 's')}, tested on {len(markets)} over {days:.0f} days")
    pooled = {margin: [] for margin in (0.0, MARGIN, 0.05)}
    at5 = []
    for check in CHECKS:
        model = lgb.LGBMClassifier(n_estimators=300, learning_rate=0.03, num_leaves=16, min_child_samples=200,
                                   subsample=0.7, subsample_freq=1, colsample_bytree=0.7, verbose=-1, random_state=1)
        model.fit(seconds.inputs(fit_start, check), fit_up)
        x = seconds.inputs(start, check)
        chance = model.predict_proba(x)[:, 1]
        before, price_up, price_down = (np.array(v) for v in zip(*(prices(m, check) for m in markets)))
        seen = np.isfinite(before)
        both = np.isfinite(price_up) & np.isfinite(price_down)
        print(f"\n{check} seconds in: calling the outcome (0.5 a coin, 1.0 perfect): Polymarket's price {auc(before[seen], won_up[seen]):.3f}, "
              f"the model {auc(chance, won_up):.3f}, the price against the starting mean alone {auc(x[:, 1], won_up):.3f}; "
              f"right side called: price {((before[seen] > 0.5) == won_up[seen]).mean():.1%}, model {((chance > 0.5) == won_up).mean():.1%}; "
              f"a share of each side costs {(price_up + price_down)[both].mean():.3f} before fees; "
              f"the price is a median {np.median(np.abs(before[seen] - 0.5)):.2f} away from 0.50")
        for margin in pooled:
            k, profit, won, cost = bets(chance, won_up, price_up, price_down, rate, margin)
            pooled[margin].append((day[k], profit[k], won[k], cost[k]))
            print("  " + line(f"margin {margin:.2f}", day[k], profit[k], won[k], cost[k], days))
        k, profit, won, cost = bets(chance, won_up, price_up, price_down, 0.05, MARGIN)
        at5.append((day[k], profit[k]))
    print("\nAll checkpoints together:")
    verdict = False
    for margin, parts in pooled.items():
        d, profit, won, cost = (np.concatenate([p[j] for p in parts]) for j in range(4))
        print("  " + line(f"margin {margin:.2f}", d, profit, won, cost, days))
        if margin == MARGIN and len(profit) >= 20:
            mean, t, first, second = clustered(profit, d)
            verdict = mean > 0 and t >= 3 and first > 0 and second > 0
            late = d >= 20778  # 2026-11-21, the first whole day at the 0.05 rate
            print(f"    since 2026-11-21: {profit[late].mean():+.4f} on {late.sum()} bets; "
                  f"every bet at the 0.05 rate: {np.concatenate([p[1] for p in at5]).mean():+.4f} on {sum(len(p[1]) for p in at5)} bets")
    print(f"Verdict at a margin of {MARGIN}: {'PASS' if verdict else 'FAIL'}")


if __name__ == "__main__":
    main()
