"""Score the live shadow run of trial 27. See PLAN_LIVE.txt.

    python research/mid_window/live_score.py WORKDIR

Reads WORKDIR/live_shadow.jsonl, pulls the outcome and the trades of each finished market (kept in
WORKDIR/live_markets.json) and prints what the plan asks for.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent.parent / "gp15"))
sys.path.insert(0, str(Path(__file__).parent))  # first, so that backtest is this folder's
from backtest import CHECKS, MARGIN, prices  # noqa: E402
from pull_opens import market as pull_market  # noqa: E402

DELAYS = (0.15, 0.5, 1.0, 2.0)
KEEP = tuple((check - 20, check + 12) for check in CHECKS)


def cost(price, rate):
    return price + rate * price * (1 - price)


def ask_at(books, when):
    """Best asks of Up and Down, and their sizes, in the first book received at or after `when`."""
    for sent, got, stamp, up, up_size, up_bid, down, down_size, down_bid in books:
        if got >= when:
            return up, up_size, down, down_size
    return None, 0.0, None, 0.0


def spread(values):
    values = np.array(values, float)
    return values.mean(), values.std(ddof=1) / np.sqrt(len(values))


def main():
    work = Path(sys.argv[1])
    rows = [json.loads(line) for line in (work / "live_shadow.jsonl").read_text().splitlines() if line.strip()]
    cache = work / "live_markets.json"
    markets = {int(k): v for k, v in json.loads(cache.read_text()).items()} if cache.exists() else {}
    for start in sorted({r["start"] for r in rows}):
        if start not in markets and time.time() > start + 480:
            found = pull_market(start, KEEP, "btc-updown-5m")
            if found:
                markets[start] = found
    cache.write_text(json.dumps(markets))
    rows = [r for r in rows if r["start"] in markets]
    print(f"{len(rows)} checkpoints in {len({r['start'] for r in rows})} finished markets, "
          f"{np.datetime64(min(r['start'] for r in rows), 's')} to {np.datetime64(max(r['start'] for r in rows) + 300, 's')} UTC")
    print(f"The Binance second was served a median {np.median([r['served'] for r in rows]) - 1:.2f}s after it closed and the chance was ready "
          f"{np.median([r['ready'] for r in rows]) - 1:.2f}s after (90th percentile {np.percentile([r['ready'] for r in rows], 90) - 1:.2f}s); "
          f"a book read took a median {np.median([b[1] - b[0] for r in rows for b in r['books']]):.2f}s")

    signalled, old_rule, old_slip = [], [], []
    for r in rows:
        m = markets[r["start"]]
        won_up, chance, rate = float(m["up"]), r["chance"], r["rate"]
        before, test_up, test_down = prices(m, r["check"])
        # trial 27's own rule on this checkpoint, with the price from the trade history
        edges = {"up": chance - cost(test_up, rate), "down": (1 - chance) - cost(test_down, rate)}
        side = max(edges, key=lambda k: -9 if np.isnan(edges[k]) else edges[k])
        if not np.isnan(edges[side]) and edges[side] >= MARGIN:
            old_rule.append((won_up if side == "up" else 1 - won_up) - (chance if side == "up" else 1 - chance) + edges[side])
            later = ask_at(r["books"], r["ready"] + 0.5)
            if later[0 if side == "up" else 2]:
                old_slip.append(cost(later[0 if side == "up" else 2], rate) - cost(test_up if side == "up" else test_down, rate))
        # the live rule: the first book after the chance is ready
        up, up_size, down, down_size = ask_at(r["books"], r["ready"])
        edges = {"up": chance - cost(up, rate) if up else -9, "down": (1 - chance) - cost(down, rate) if down else -9}
        side = max(edges, key=edges.get)
        if edges[side] < MARGIN:
            continue
        bet = {"check": r["check"], "won": won_up if side == "up" else 1 - won_up, "seen": cost(up if side == "up" else down, rate),
               "dollars": (up_size * up) if side == "up" else (down_size * down), "test": cost(test_up if side == "up" else test_down, rate)}
        for delay in DELAYS:
            later = ask_at(r["books"], r["ready"] + delay)
            price = later[0] if side == "up" else later[2]
            bet[delay] = cost(price, rate) if price else np.nan
        signalled.append(bet)

    print(f"\nTrial 27's own rule on these markets (price from the trade history): {len(old_rule)} bets"
          + (f", profit a share {spread(old_rule)[0]:+.4f} (standard error {spread(old_rule)[1]:.4f})" if len(old_rule) > 1 else ""))
    if len(old_slip) > 1:
        print(f"  on those bets the live cost 0.5s after the chance was ready, minus the test's cost: {spread(old_slip)[0]:+.4f} ({spread(old_slip)[1]:.4f}). "
              "Added 2026-12-08 after the first look: bets picked on the live ask make the slip below look too good, bets picked on the test's price make this one look too bad; the truth is between")
    print(f"Live rule: {len(signalled)} bets signalled at the first book after the chance was ready "
          f"({len(signalled) / max(len(rows), 1):.0%} of checkpoints); the ask taken held a median ${np.median([b['dollars'] for b in signalled]) if signalled else 0:.0f}")
    if len(signalled) < 2:
        return
    print("  filled after   bets   won     cost    profit a share (s.e.)   slip against the test's cost (s.e.), on bets with both")
    for delay in DELAYS:
        have = [b for b in signalled if not np.isnan(b[delay])]
        profit = spread([b["won"] - b[delay] for b in have])
        both = [b[delay] - b["test"] for b in have if not np.isnan(b["test"])]
        slip = spread(both) if len(both) > 1 else (np.nan, np.nan)
        print(f"  {delay:>5.2f}s       {len(have):>5}  {np.mean([b['won'] for b in have]):.1%}  {np.mean([b[delay] for b in have]):.3f}   "
              f"{profit[0]:+.4f} ({profit[1]:.4f})        {slip[0]:+.4f} ({slip[1]:.4f}) on {len(both)}")
    print("  by checkpoint, filled after 0.50s:")
    for check in CHECKS:
        have = [b for b in signalled if b["check"] == check and not np.isnan(b[0.5])]
        both = [b[0.5] - b["test"] for b in have if not np.isnan(b["test"])]
        if len(have) > 1 and len(both) > 1:
            print(f"    {check:>3}s in: {len(have)} bets, profit {spread([b['won'] - b[0.5] for b in have])[0]:+.4f}, slip {spread(both)[0]:+.4f} ({spread(both)[1]:.4f})")
    have = [b for b in signalled if not np.isnan(b[0.5]) and not np.isnan(b["test"])]
    if len(signalled) < 150 or len(have) < 2:
        print(f"\nNot decided: {len(signalled)} of 150 bets.")
        return
    slip, profit = spread([b[0.5] - b["test"] for b in have]), spread([b["won"] - b[0.5] for b in signalled if not np.isnan(b[0.5])])
    low, high = (0.0075, 0.0075) if len(signalled) >= 500 else (0.005, 0.010)
    if slip[0] >= high:
        print(f"\nDecision by the plan: DROPPED. Slip {slip[0]:+.4f} a share at 0.5s.")
    elif slip[0] <= low and profit[0] > -2 * profit[1]:
        print(f"\nDecision by the plan: TO A PAPER TRIAL. Slip {slip[0]:+.4f} a share at 0.5s, shadow profit {profit[0]:+.4f}.")
    else:
        print(f"\nNot decided: slip {slip[0]:+.4f} is between the lines, or shadow profit is too low. Run on to 500 bets.")


if __name__ == "__main__":
    main()
