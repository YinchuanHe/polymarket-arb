"""Screen: did buying the favoured side late in hourly, 4-hour and daily crypto "Up or Down" markets pay?
Usage: clock_favourite.py pull OUTFILE SLUG WINDOW KEEP FIRST_START LAST_START
           e.g. pull btc1h.json btc-updown-1h 3600 900 1796400000 1797220000   (taker trades of the last KEEP seconds)
       clock_favourite.py report FILE [FILE ...]

Trial 40 found that the side daily share markets already favour in their last ten minutes wins more often than
its price says. This looks for the same shape in crypto markets that close on the hour. Read requests only.
"""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import requests

session = requests.Session()
session.headers["User-Agent"] = "research-screen/0.1"


def get(url, params):
    for attempt in range(6):
        try:
            r = session.get(url, params=params, timeout=30)
            if r.status_code == 200:
                return r.json()
        except requests.RequestException:
            pass
        time.sleep(1 + 2 * attempt)
    return None


def market(slug, window, keep, start):
    events = get("https://gamma-api.polymarket.com/events", {"slug": f"{slug}-{start}"})
    if not events:
        return None
    m, end = events[0]["markets"][0], start + window
    prices = json.loads(m.get("outcomePrices") or "[]")
    if not m.get("closed") or sorted(prices) != ["0", "1"]:
        return None
    rows, cursor = [], None
    while True:  # newest first: the end of the market is on the first pages
        page = get("https://data-api.polymarket.com/v2/trades",
                   {"condition": m["conditionId"], "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})})
        if page is None:
            return None
        for t in page["data"]:
            buys = t["side"] == "BUY"
            if 0 < end - t["timestamp"] <= keep:
                rows.append([end - t["timestamp"], int((t["outcome_index"] == 0) == buys), round(t["price"] if buys else 1 - t["price"], 4),
                             round(t["size"], 2)])
        cursor = page["pagination"].get("next_cursor")
        if not page["pagination"].get("has_more") or not page["data"] or page["data"][-1]["timestamp"] < end - keep:
            break
    return {"start": start, "up": prices[0] == "1", "rate": (m.get("feeSchedule") or {}).get("rate") if m.get("feesEnabled") else 0,
            "volume": float(m.get("volume") or 0), "trades": rows[::-1]}


def pull(out, slug, window, keep, first, last):
    starts = list(range(first, last + 1, window))   # FIRST_START must be a real start: the 4-hour and daily series are offset
    with ThreadPoolExecutor(4) as pool:
        found = [m for m in pool.map(lambda s: market(slug, window, keep, s), starts) if m]
    json.dump({"slug": slug, "window": window, "keep": keep, "markets": found}, open(out, "w"))
    print(slug, len(starts), "asked,", len(found), "read")


TIME = [(900, 600), (600, 300), (300, 120), (120, 30), (30, 0)]
COST = [(0.5, 0.7), (0.7, 0.9), (0.9, 0.98)]


def cell(rows):
    """Bets, share won, cents a share after the fee, t by day."""
    r = np.array(rows)
    profit = r[:, 1] - r[:, 0] - r[:, 2]
    days = {}
    for d, p in zip(r[:, 3], profit):
        days.setdefault(d, []).append(p)
    sums = np.array([sum(v) - profit.mean() * len(v) for v in days.values()])
    t = profit.sum() / np.sqrt((sums ** 2).sum()) if (sums ** 2).sum() else 0.0
    return f"{len(r):4d} bets {len(days):2d} days paid {r[:, 0].mean():.3f} won {r[:, 1].mean():4.0%} {100 * profit.mean():+6.2f}c (t {t:+.1f})"


def report(files):
    for f in files:
        d = json.load(open(f))
        ms = d["markets"]
        if not ms:
            continue
        day = lambda m: time.strftime("%Y-%m-%d", time.gmtime(m["start"]))
        usd = sum(c * s for m in ms for _, _, c, s in m["trades"])
        print(f"\n{d['slug']}: {len(ms)} markets, {day(ms[0])} to {day(ms[-1])}, fee rates {sorted({m['rate'] for m in ms})}, "
              f"${usd:,.0f} taken in the last {d['keep']} s (${usd / len(ms):,.0f} a market), whole-life volume ${np.mean([m['volume'] for m in ms]):,.0f} a market")
        print("  one bet a market and cell: the first taker buy at that price with that many seconds left; fee in")
        for lo, hi in COST:
            for late, early in TIME:
                rows = []
                for m in ms:
                    hit = next((t for t in m["trades"] if early < t[0] <= late and lo < t[2] <= hi), None)
                    if hit:
                        rows.append((hit[2], float(bool(hit[1]) == m["up"]), (m["rate"] or 0) * hit[2] * (1 - hit[2]), hash(day(m))))
                print(f"  paid {lo:.2f}-{hi:.2f}, {late:3d}-{early:3d} s left: " + (cell(rows) if len(rows) >= 15 else f"{len(rows)} bets"))


if __name__ == "__main__":
    if sys.argv[1] == "pull":
        pull(sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5]), int(sys.argv[6]), int(sys.argv[7]))
    else:
        report(sys.argv[2:])
