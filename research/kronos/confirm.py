"""Trial 31: trial 30's rule A, with its cut-offs as numbers, on markets trial 30 did not score. See PLAN_CONFIRM.txt.

    python research/kronos/confirm.py WORKDIR

Needs set_btc15e.npz (pull_earlier.py, build_set.py) and kronos_btc15e.npz (predict.py), and trial 30's
set_btc15.npz and kronos_btc15.npz. Prints the Ether lines if set_eth15.npz and kronos_eth15.npz are there.
"""
import sys
from pathlib import Path

import numpy as np

from backtest import DAY, SET_DAYS, clustered

LOW, HIGH, TODAY = 0.3125, 0.75, 0.05


def bets(view, known, keep):
    """The rule's bets among the markets in keep: day, won, price, today's fee, the fee charged, dollars in the entry seconds, 1 if Up."""
    s = view["s_open"]
    go_up, go_down = keep & (s >= HIGH), keep & (s <= LOW)
    k = (go_up & np.isfinite(known["price_up"])) | (go_down & np.isfinite(known["price_down"]))
    side_up = go_up[k]
    won = np.where(side_up, known["up"][k], 1 - known["up"][k])
    price = np.where(side_up, known["price_up"][k], known["price_down"][k])
    spread = price * (1 - price)
    exponent = known["exponent"][k] if "exponent" in known else 1.0
    said, bar_up = (go_up | go_down), view["bar_up"].astype(float)
    match = (np.where(go_up, 1.0, 0.0)[said] == bar_up[said]).mean(), (np.where(go_up, 1.0, 0.0)[said] == known["up"][said]).mean(), said.sum()
    return dict(day=known["start"][k] // DAY, won=won, price=price, today=TODAY * spread, charged=known["rate"][k] * spread ** exponent,
                usd=known["usd"][k], up=side_up, match=match, markets=keep.sum())


def join(*parts):
    return {key: np.concatenate([p[key] for p in parts]) for key in ("day", "won", "price", "today", "charged", "usd", "up")}


def line(label, b, verdict=False):
    profit = b["won"] - b["price"] - b["today"]
    mean, t, first, second = clustered(profit, b["day"])
    print(f"  {label}: {len(profit)} bets over {len(np.unique(b['day']))} days, {b['up'].mean():.0%} of them Up, won {b['won'].mean():.2%} at a price of {b['price'].mean():.3f}: "
          f"profit a share at today's fee {mean:+.4f} (t {t:+.1f} by day), halves {first:+.4f} {second:+.4f}; at the fee charged {(b['won'] - b['price'] - b['charged']).mean():+.4f}")
    return (mean, t, first, second) if verdict else None


def main():
    work = Path(sys.argv[1])
    old_view, old = np.load(work / "kronos_btc15.npz"), np.load(work / "set_btc15.npz")
    new_view, new = np.load(work / "kronos_btc15e.npz"), np.load(work / "set_btc15e.npz")
    assert (old_view["start"] == old["start"]).all() and (new_view["start"] == new["start"]).all()
    cut = old["start"][0] + SET_DAYS * DAY
    earlier = bets(new_view, new, np.isfinite(new_view["s_open"]))
    first30 = bets(old_view, old, np.isfinite(old_view["s_open"]) & (old["start"] < cut))
    trial30 = bets(old_view, old, np.isfinite(old_view["s_open"]) & (old["start"] >= cut))
    fresh = join(earlier, first30)

    print(f"15-minute Bitcoin, rule A with trial 30's cut-offs (Up where s >= {HIGH}, Down where s <= {LOW}), every bet charged {TODAY} x p(1-p)")
    print(f"New markets: {earlier['markets']} in the 240 days before trial 30 and {first30['markets']} in its first 30 days")
    for name, part in (("the 240 days before", earlier), ("trial 30's first 30 days", first30)):
        bar, outcome, n = part["match"]
        print(f"  {name}: the favoured side matched the next Binance bar {bar:.1%} and Polymarket's outcome {outcome:.1%} of {n} times")
    mean, t, first, second = line("All new markets", fresh, verdict=True)
    line("  the 240 days before", earlier)
    line("  trial 30's first 30 days", first30)
    for name, pick in (("Up bets", fresh["up"]), ("Down bets", ~fresh["up"])):
        line(f"  {name}", {key: value[pick] for key, value in fresh.items()})
    usd = fresh["usd"]
    print(f"  dollars traded in the entry seconds of the markets bet on: median ${np.median(usd):.0f}, a quarter under ${np.percentile(usd, 25):.0f}, a quarter over ${np.percentile(usd, 75):.0f}")
    line("Trial 30's own bets, for comparison", trial30)
    pooled = line("Pooled with trial 30's bets", join(fresh, trial30), verdict=True)
    passed = mean > 0 and t >= 2 and first > 0 and second > 0 and pooled[1] >= 3
    print(f"\nVerdict (new markets: above zero, t of 2 or more, both halves; pooled: t of 3 or more): {'PASS' if passed else 'FAIL'}")

    if (work / "kronos_eth15.npz").exists() and (work / "set_eth15.npz").exists():
        view, known = np.load(work / "kronos_eth15.npz"), np.load(work / "set_eth15.npz")
        assert (view["start"] == known["start"]).all()
        done = np.isfinite(view["s_open"])
        print(f"\n15-minute Ether, the same rule, the hours of trial 30 (not new evidence, not part of the verdict); {done.sum()} of {len(done)} markets have a view")
        whole = bets(view, known, done)
        bar, outcome, n = whole["match"]
        print(f"  the favoured side matched the next Binance bar {bar:.1%} and Polymarket's outcome {outcome:.1%} of {n} times")
        line("All 120 days", whole)
        print(f"  dollars traded in the entry seconds of the markets bet on: median ${np.median(whole['usd']):.0f}")


if __name__ == "__main__":
    main()
