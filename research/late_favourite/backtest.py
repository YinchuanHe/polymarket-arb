"""Trial 42: the favourite in the last 30 seconds of 5-minute Bitcoin markets. The rule and the pass bar are in PLAN.txt.
Usage: backtest.py A.json B.json        (files written by pull.py)
"""
import json
import sys
import time

import numpy as np

FEE, LO, HI, LAST = 0.05, 0.90, 0.98, 30
files = [json.load(open(f)) for f in sys.argv[1:]]
day = lambda m: time.strftime("%Y-%m-%d", time.gmtime(m["start"]))


def trigger(m):
    """The first taker buy of a side at LO <= price < HI with LAST seconds or less left, before the end."""
    return next((t for t in m["trades"] if 0 < t[0] <= LAST and LO <= t[2] < HI), None)


def follower(m, trig, wait):
    """The first taker buy of the same side stamped `wait` or more seconds after the trigger and before the end."""
    return next((t for t in m["trades"] if 0 < t[0] <= trig[0] - wait and t[1] == trig[1]), None)


def line(name, bets):
    """bets: (day, price, won). Mean profit a share after the fee, t clustered by day, halves by day."""
    if len(bets) < 2:
        return print(f"{name:<44} {len(bets)} bets")
    days = sorted({d for d, _, _ in bets})
    profit = {d: [] for d in days}
    for d, p, won in bets:
        profit[d].append(won - p - FEE * p * (1 - p))
    every = np.concatenate([profit[d] for d in days])
    sums = np.array([sum(profit[d]) - every.mean() * len(profit[d]) for d in days])
    t = every.sum() / np.sqrt((sums ** 2).sum())
    half = len(days) // 2
    first, second = (np.concatenate([profit[d] for d in part]) if part else np.array([np.nan]) for part in (days[:half], days[half:]))
    up = sum(sum(profit[d]) > 0 for d in days)
    print(f"{name:<44} {len(every):5d} {len(days):3d} {np.mean([p for _, p, _ in bets]):.3f} {np.mean([w for _, _, w in bets]):6.1%} "
          f"{100 * every.mean():+6.2f} {t:+6.2f} {100 * first.mean():+6.2f} {100 * second.mean():+6.2f}  {up}/{len(days)}")


HEAD = f"{'':<44} {'bets':>5} {'days':>3} {'paid':>5} {'won':>6} {'c/sh':>6} {'t':>6} {'half 1':>6} {'half 2':>6}  days up"
for name, sample in [("A and B", [m for f in files for m in f])] + [(f"sample {'AB'[i]}", f) for i, f in enumerate(files)]:
    sample = sorted(sample, key=lambda m: m["start"])
    rule, late = [], {1: [], 2: [], 5: []}
    cells = {}
    lost, usd_trigger, usd_all = [], [], 0.0
    for m in sample:
        trig = trigger(m)
        usd_all += sum(c * s for left, _, c, s in m["trades"] if 0 < left <= LAST and LO <= c < HI)
        if not trig:
            continue
        won = float(bool(trig[1]) == m["up"])
        rule.append((day(m), trig[2], won))
        usd_trigger.append(trig[2] * trig[3])
        cells.setdefault(("paid 0.90 to 0.95" if trig[2] < 0.95 else "paid 0.95 to 0.98"), []).append(rule[-1])
        cells.setdefault(("30 to 15 s left" if trig[0] > 15 else "15 to 5 s left" if trig[0] > 5 else "5 to 0 s left"), []).append(rule[-1])
        if not won and m["beat"] and m["final"]:
            lost.append(abs(m["final"] / m["beat"] - 1))
        for wait in late:
            f = follower(m, trig, wait)
            if f and f[2] < HI:
                late[wait].append((day(m), f[2], won))
    print(f"\n=== {name}: {len(sample)} markets, {day(sample[0])} to {day(sample[-1])}, fee rate applied {FEE} ===")
    print(HEAD)
    line("the rule (first buy at the limits)", rule)
    for wait in late:
        line(f"follower, {wait} s or more after the trigger", late[wait])
    for key in ("paid 0.90 to 0.95", "paid 0.95 to 0.98", "30 to 15 s left", "15 to 5 s left", "5 to 0 s left"):
        line("  " + key, cells.get(key, []))
    ndays = len({day(m) for m in sample})
    print(f"bets a day {len(rule) / ndays:.0f}; trigger trade median ${np.median(usd_trigger):,.0f}, mean ${np.mean(usd_trigger):,.0f}; "
          f"all taker buys at the limits ${usd_all / ndays:,.0f} a day")
    if lost:
        print(f"bets lost {len(lost)}: the closing price was a median {np.median(lost):.4%} from the reference, under 0.01% in {np.mean(np.array(lost) < 1e-4):.0%}")
