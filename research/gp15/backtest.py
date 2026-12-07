"""Trial 23: the model's bets at the prices takers paid at the start of each market. See PLAN.txt.

    python research/gp15/backtest.py WORKDIR [BARS OPENS SECONDS]    # e.g. bars_BTCUSDT_5m.npy opens_5m.json 300
"""
import json
import sys
from pathlib import Path

import lightgbm as lgb
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import features  # noqa: E402

FIRST, LAST = 2, 30  # seconds after the start in which the bet is bought


def entry(market, side_up):
    """Price of the first taker buy of the side in the entry seconds, the other side's, the last price before the start."""
    mine = other = before = None
    for dt, long_up, up_price, usd in market["trades"]:
        if dt < 0:
            before = up_price if side_up else 1 - up_price
        elif FIRST <= dt < LAST and 0.01 < up_price < 0.99:
            if bool(long_up) == side_up and mine is None:
                mine = up_price if side_up else 1 - up_price
            if bool(long_up) != side_up and other is None:
                other = 1 - up_price if side_up else up_price  # the other side's own price
    return mine, other, before


def fee(market, p):
    rate, exponent = market["fee"]
    return (rate or 0) * (p * (1 - p)) ** (exponent or 1)


def clustered(profit, day):
    """Mean, t clustered by day, and the mean in each half of the days."""
    n, mean = len(profit), profit.mean()
    days = np.unique(day)
    sums = np.array([(profit[day == d] - mean).sum() for d in days])
    t = mean * n / np.sqrt((sums ** 2).sum() * len(days) / (len(days) - 1))
    middle = days[len(days) // 2]
    return mean, t, profit[day < middle].mean(), profit[day >= middle].mean()


def report(name, markets, picks, bar_up):
    """picks: {start: True for Up, False for Down}."""
    rows, unfilled = [], 0
    for m in markets:
        side = picks.get(m["start"])
        if side is None:
            continue
        price, other, before = entry(m, side)
        if price is None:
            unfilled += 1
            continue
        won = m["up"] == side
        rows.append((m["start"] // 86400, won - price - fee(m, price), won, bar_up[m["start"]] == side, price,
                     other if other is not None else np.nan, (won - before - fee(m, before)) if before else np.nan,
                     price + fee(m, price), price + 0.05 * price * (1 - price)))
    print(f"\n{name}: {len(rows) + unfilled} signals, {unfilled} with no buy of that side in seconds {FIRST} to {LAST}")
    if len(rows) < 20:
        return print("  too few bets")
    a = np.array(rows, float)
    mean, t, first, second = clustered(a[:, 1], a[:, 0])
    print(f"  {len(a)} bets: won {a[:, 2].mean():.2%} on Polymarket's outcome, {a[:, 3].mean():.2%} on the Binance bar")
    print(f"  price paid {a[:, 4].mean():.3f} (the other side cost {np.nanmean(a[:, 5]):.3f} at the same time); with the fee charged "
          f"then {a[:, 7].mean():.2%} of bets must win, with the fee since 2026-11-20 (rate 0.05) {a[:, 8].mean():.2%}")
    late = a[:, 0] >= 20778  # 2026-11-21, the first whole day at the 0.05 rate
    print(f"  the same bets at the 0.05 rate: {(a[:, 2] - a[:, 8]).mean():+.4f} a share; the {late.sum()} bets since the rate changed: "
          f"{a[late, 1].mean() if late.any() else float('nan'):+.4f}")
    print(f"  profit a share {mean:+.4f} (t {t:+.1f} by day); first half {first:+.4f}, second half {second:+.4f}")
    ref = a[np.isfinite(a[:, 6]), 6]
    print(f"  at the last price before the start (not tradable): {ref.mean():+.4f} a share on {len(ref)} bets")
    return mean, t, first, second


def main():
    work = Path(sys.argv[1])
    bars, opens, step = (sys.argv[2], sys.argv[3], int(sys.argv[4])) if len(sys.argv) > 4 else ("bars_BTCUSDT.npy", "opens_all.json", 900)
    markets = sorted(json.loads((work / opens).read_text()), key=lambda m: m["start"])
    t, x, up = features.build(np.load(work / bars), step)
    first = markets[0]["start"]
    fit = (t >= first - 730 * 86400) & (t < first)
    model = lgb.LGBMClassifier(n_estimators=200, learning_rate=0.02, num_leaves=8, min_child_samples=400,
                               subsample=0.7, subsample_freq=1, colsample_bytree=0.7, verbose=-1, random_state=1)
    model.fit(x[fit], up[fit])
    known = model.predict_proba(x[fit])[:, 1]
    row = {int(v): i for i, v in enumerate(t)}
    markets = [m for m in markets if m["start"] in row]
    index = np.array([row[m["start"]] for m in markets])
    score = model.predict_proba(x[index])[:, 1]
    bar_up = {m["start"]: bool(up[i]) for m, i in zip(markets, index)}
    pm_up = np.array([m["up"] for m in markets])
    days = (markets[-1]["start"] - first) / 86400
    print(f"{len(markets)} markets over {days:.0f} days from {np.datetime64(first, 's')}; fee rates {sorted({str(m['fee']) for m in markets})}")
    print(f"Up won {pm_up.mean():.2%} on Polymarket, the Binance bar closed up {up[index].mean():.2%}, the two agree in {(pm_up == up[index]).mean():.2%}")
    usd = [sum(u for dt, lu, p, u in m["trades"] if FIRST <= dt < LAST) for m in markets]
    print(f"Takers trade a median ${np.median(usd):,.0f} in seconds {FIRST} to {LAST} (10th percentile ${np.percentile(usd, 10):,.0f})")

    def tails(values, low, high, against=False):
        return {m["start"]: bool(v > high) != against for m, v in zip(markets, values) if v > high or v < low}

    results = {}
    results["primary"] = report("Primary: model, 3% tails", markets, tails(score, *np.quantile(known, [0.03, 0.97])), bar_up)
    results["A"] = report("Secondary A: model, 10% tails", markets, tails(score, *np.quantile(known, [0.10, 0.90])), bar_up)
    j = features.NAMES.index("pos16")
    results["B"] = report("Secondary B: against pos16, 3% tails", markets,
                          tails(x[index, j], *np.quantile(x[fit, j], [0.03, 0.97]), against=True), bar_up)
    mean, t_value, first_half, second_half = results["primary"] or (0, 0, 0, 0)
    passed = mean > 0 and t_value >= 3 and first_half > 0 and second_half > 0
    print(f"\nVerdict: {'PASS' if passed else 'FAIL'} (primary needs profit above zero, t of 3 or more, both halves above zero)")


if __name__ == "__main__":
    main()
