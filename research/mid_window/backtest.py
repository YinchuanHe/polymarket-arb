"""Trial 27: buying during the window of 5-minute Bitcoin markets. See PLAN.txt.

    python research/mid_window/backtest.py WORKDIR                                   # trial 27, 5-minute Bitcoin
    python research/mid_window/backtest.py WORKDIR SECONDS OPENS [WINDOW CHECKS one]  # trials 37 and 38

Trial 27 needs seconds.npz (first_seconds/pull_seconds.py), set_btc5.npz (first_seconds/build.py, for the starts and
outcomes of the fitting markets) and opens_btc5_mid.json (gp15/pull_opens.py with ranges around the checkpoints).
With SECONDS and OPENS named, the fitting markets come from OPENS too. WINDOW is the market's length in seconds,
CHECKS the checkpoints as 300,600,... and "one" fits a single model for all checkpoints (PLAN_HOURLY.txt).
"fit=2026-11-10" fits on every window before that day with the outcome the rule gives on Binance's own price, and
tests on every market in OPENS.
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

    def inputs(self, start, check, gone=False):
        """What is known one second after the checkpoint, for each market start. `gone` adds the share of the window gone."""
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
        return np.column_stack(columns + ([np.full(len(s), check / WINDOW)] if gone else []))


def prices(market, check):
    """Last Up price in the 20 seconds before the checkpoint; first taker buy price of Up and of Down 2 to 10 seconds
    after it; the dollars of the smaller of those two buys."""
    before = up = down = np.nan
    paid = [np.nan, np.nan]
    for dt, long_up, up_price, usd in market["trades"]:
        if check - 20 <= dt < check:
            before = up_price
        elif check + 2 <= dt < check + 10 and 0.01 < up_price < 0.99:
            if long_up and np.isnan(up):
                up, paid[0] = up_price, usd
            if not long_up and np.isnan(down):
                down, paid[1] = 1 - up_price, usd
    return before, up, down, min(paid)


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


def fit_model(x, up):
    model = lgb.LGBMClassifier(n_estimators=300, learning_rate=0.03, num_leaves=16, min_child_samples=200,
                               subsample=0.7, subsample_freq=1, colsample_bytree=0.7, verbose=-1, random_state=1)
    return model.fit(x, up)


def run(work, seconds_file="seconds.npz", opens_file="opens_btc5_mid.json", set_file="set_btc5.npz", one=False, fit_until=None):
    """Fit on the early markets, bet the late ones, print every line of the plan. Returns the verdict and, for the
    plan's margin, the day and profit of every bet (and of the same bets at the 0.05 rate)."""
    seconds = Seconds(work / seconds_file)
    markets = sorted(json.loads((work / opens_file).read_text()), key=lambda m: m["start"])
    if fit_until:  # no market to fit on: every window before `fit_until`, with the outcome its rule gives on Binance's price
        known_start = np.arange(seconds.t0 - seconds.t0 % -WINDOW + 2 * WINDOW, fit_until - WINDOW, WINDOW)
        mean60 = lambda at: (seconds.c_close[at - seconds.t0] - seconds.c_close[at - seconds.t0 - 60]) / 60  # noqa: E731
        known_up = (mean60(known_start + WINDOW) >= mean60(known_start)).astype(float)
    elif set_file:
        known = np.load(work / set_file)
        known_start, known_up = known["start"], known["up"]
    else:
        known_start, known_up = np.array([m["start"] for m in markets]), np.array([m["up"] for m in markets], float)
    span = (known_start[-1] - known_start[0]) / DAY
    cut = fit_until or int(known_start[0]) + (FIT_DAYS * DAY if span >= 119 else int(span * FIT_DAYS / 120) * DAY)
    fit = (known_start < cut) & seconds.usable(known_start)
    fit_start, fit_up = known_start[fit], known_up[fit]
    markets = [m for m in markets if m["start"] >= cut and seconds.usable(np.array(m["start"]))]
    start = np.array([m["start"] for m in markets])
    won_up = np.array([m["up"] for m in markets], float)
    rate = np.array([m["fee"][0] or 0.0 for m in markets])
    day = start // DAY
    days = (start[-1] - start[0]) / DAY
    print(f"fitted on {fit.sum()} markets before {np.datetime64(cut, 's')}, tested on {len(markets)} over {days:.0f} days; "
          f"fee rates charged in the test: {dict(zip(*np.unique(rate, return_counts=True)))}")
    pooled = {margin: [] for margin in (0.0, MARGIN, 0.05)}
    at5 = []
    shared = fit_model(np.vstack([seconds.inputs(fit_start, c, True) for c in CHECKS]), np.tile(fit_up, len(CHECKS))) if one else None
    for check in CHECKS:
        model = shared or fit_model(seconds.inputs(fit_start, check), fit_up)
        x = seconds.inputs(start, check, one)
        chance = model.predict_proba(x)[:, 1]
        before, price_up, price_down, paid = (np.array(v) for v in zip(*(prices(m, check) for m in markets)))
        seen = np.isfinite(before)
        both = np.isfinite(price_up) & np.isfinite(price_down)
        print(f"\n{check} seconds in: calling the outcome (0.5 a coin, 1.0 perfect): Polymarket's price {auc(before[seen], won_up[seen]):.3f}, "
              f"the model {auc(chance, won_up):.3f}, the price against the starting mean alone {auc(x[:, 1], won_up):.3f}; "
              f"right side called: price {((before[seen] > 0.5) == won_up[seen]).mean():.1%}, model {((chance > 0.5) == won_up).mean():.1%}; "
              f"a share of each side costs {(price_up + price_down)[both].mean():.3f} before fees; "
              f"the price is a median {np.median(np.abs(before[seen] - 0.5)):.2f} away from 0.50; "
              f"both sides bought in the eight seconds in {both.mean():.0%} of markets, the smaller buy a median ${np.nanmedian(paid[both]):.0f}")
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
            late = d >= 20778  # 2026-11-21, the first whole day at Bitcoin's 0.05 rate
            d5, p5 = (np.concatenate([p[j] for p in at5]) for j in range(2))
            print(f"    since 2026-11-21: {profit[late].mean():+.4f} on {late.sum()} bets; "
                  f"every bet at the 0.05 rate: {p5.mean():+.4f} on {len(p5)} bets (t {clustered(p5, d5)[1]:+.1f})")
            kept = (d, profit, d5, p5)
    print(f"Verdict at a margin of {MARGIN}: {'PASS' if verdict else 'FAIL'}")
    return verdict, kept


def main():
    global WINDOW, CHECKS
    work = Path(sys.argv[1])
    if len(sys.argv) == 2:
        run(work)
        return
    if len(sys.argv) > 4:
        WINDOW, CHECKS = int(sys.argv[4]), tuple(int(c) for c in sys.argv[5].split(","))
    until = [int(np.datetime64(a[4:], "s").astype(int)) for a in sys.argv[6:] if a.startswith("fit=")]
    run(work, sys.argv[2], sys.argv[3], None, "one" in sys.argv[6:], until[0] if until else None)


if __name__ == "__main__":
    main()
