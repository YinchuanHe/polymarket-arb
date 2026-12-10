"""Trial 40 (PLAN_FAVOURITE.txt): in the ten minutes before the 16:00 New York close, the first taker buy at a
price above 0.50 and at most 0.90, one share a market, held to resolution. Days before 2026-09-16 only.
Usage: favourite.py OUTDIR SERIES.json [TRIAL39_BETS.json]   (public data, cached in OUTDIR; SERIES.json is
the list of series trial 39's backtest.py saved)"""
import collections
import datetime as dt
import json
import os
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import requests

OUT, SERIES = sys.argv[1], sys.argv[2]
NY = ZoneInfo("America/New_York")
BEFORE = "2026-09-16"
HALF_DAYS = {"2025-11-28", "2025-12-24", "2026-07-02"}
RATE = 0.05
G, D = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com"
INDEX = ("spx", "spy", "ndx", "russell-2000", "dow-jones")
STRIKE = ("daily-close-uo", "multi-strikes-weekly")


def get(url, params=None):
    for a in range(7):
        try:
            r = requests.get(url, params=params, headers={"User-Agent": "research-screen/0.1"}, timeout=40)
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
        time.sleep(2 + 4 * a)
    return None


def markets():
    rows = []
    for slug in json.load(open(SERIES)):
        off = 0
        while True:
            page = get(G + "/events", {"series_slug": slug, "closed": "true", "end_date_max": BEFORE + "T12:00:00Z",
                                       "limit": 100, "offset": off}) or []
            rows += [{"series": slug, "cond": m["conditionId"], "end": m.get("endDate"),
                      "px": json.loads(m.get("outcomePrices") or "[]"),
                      "fee": (m.get("feeSchedule") or {}).get("rate") if m.get("feesEnabled") else 0}
                     for e in page for m in e.get("markets") or [] if m.get("endDate")]
            off += len(page)
            if len(page) < 100:
                break
    return rows


def tape(m):
    """Taker rows of one market, oldest first, cached. Returns 1 when the tape is on disk."""
    path = f"{OUT}/trades/{m['cond']}.json"
    if os.path.exists(path):
        return 1
    rows, cursor = [], None
    for _ in range(80):
        j = get(D + "/v2/trades", {"condition": m["cond"], "limit": 1000, "takerOnly": "true",
                                   **({"cursor": cursor} if cursor else {})})
        if j is None:
            return 0
        rows += [(x["timestamp"], x["outcome_index"], x["side"], x["price"], x["size"]) for x in j["data"]]
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not (j.get("pagination") or {}).get("has_more") or not cursor:
            break
    json.dump(rows[::-1], open(path, "w"))
    return 1


def end_ny(m):
    return dt.datetime.strptime(m["end"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc).astimezone(NY)


def kind_of(slug):
    under = next(slug[:-len(k) - 1] for k in ("daily-up-or-down", "daily-up-down", *STRIKE) if slug.endswith("-" + k))
    return ("index " if under in INDEX else "share ") + ("above strike" if slug.endswith(STRIKE) else "up or down")


def line(name, rows, days, col=4):
    """rows: (day, kind, price, won, profit at 0.05, profit at own fee, dollars). Prints one line, returns the test figures."""
    if not rows:
        print(f"{name:<34} no bets")
        return None
    n = len(rows)
    x = [r[col] * 100 for r in rows]
    mean = sum(x) / n
    by_day = collections.defaultdict(list)
    for r in rows:
        by_day[r[0]].append(r[col] * 100 - mean)
    nd = len(by_day)
    t = mean * n / (nd / (nd - 1) * sum(sum(v) ** 2 for v in by_day.values())) ** .5 if nd > 1 else float("nan")
    first = set(days[:len(days) // 2])
    h1 = [r[col] * 100 for r in rows if r[0] in first]
    h2 = [r[col] * 100 for r in rows if r[0] not in first]
    m1, m2 = (statistics.mean(h) if h else float("nan") for h in (h1, h2))
    sums = collections.defaultdict(float)
    for r in rows:
        sums[r[0]] += r[col]
    usd = [r[6] for r in rows]
    at100 = sum(min(100, r[6]) / r[2] * r[col] for r in rows) / len(days)
    print(f"{name:<34}{n:>6}{nd:>5}{n / len(days):>6.1f}{sum(r[2] for r in rows) / n:>7.3f}{sum(r[3] for r in rows) / n:>6.0%}"
          f"{mean:>+8.2f}{t:>7.2f}{m1:>+8.2f}{m2:>+8.2f}{sum(v > 0 for v in sums.values()):>5}/{nd:<4}"
          f"{statistics.median(usd):>7.0f}{sum(usd) / len(days):>9.0f}{at100:>9.2f}")
    return mean, t, m1, m2, nd


def main():
    os.makedirs(OUT + "/trades", exist_ok=True)
    path = OUT + "/markets.json"
    if not os.path.exists(path):
        json.dump(markets(), open(path, "w"))
    pulled = json.load(open(path))
    drop = collections.Counter()
    keep = []
    for m in pulled:
        e = end_ny(m)
        d = e.strftime("%Y-%m-%d")
        if d >= BEFORE:
            drop["ended on or after 2026-09-16"] += 1
        elif e.strftime("%H:%M") != "16:00":
            drop["end time is not 16:00 New York"] += 1
        elif d in HALF_DAYS:
            drop["half-day"] += 1
        elif sorted(m["px"]) != ["0", "1"]:
            drop["not resolved to 0 or 1"] += 1
        else:
            keep.append((d, int(e.timestamp()), m))
    with ThreadPoolExecutor(6) as ex:
        got = sum(ex.map(tape, [m for _, _, m in keep]))
    bets, days, empty, counts = [], set(), 0, collections.Counter()
    for d, close, m in keep:
        try:
            trades = json.load(open(f"{OUT}/trades/{m['cond']}.json"))
        except Exception:
            drop["no tape"] += 1
            continue
        if not trades:
            empty += 1
            continue
        days.add(d)
        kind = kind_of(m["series"])
        counts[kind] += 1
        for t, i, side, p, size in sorted(trades, key=lambda r: r[0]):  # stable: one second keeps the tape's order
            if side == "BUY" and close - 600 <= t < close and 0.50 < p <= 0.90:
                won = m["px"][i] == "1"
                bets.append((d, kind, p, won, won - p - RATE * p * (1 - p), won - p - (m["fee"] or 0) * p * (1 - p), p * size))
                break
    days = sorted(days)
    print(f"Trial 40. Markets pulled: {len(pulled)}; kept {len(keep)}, tapes on disk {got}, with no taker trade at all {empty}")
    print(f"Dropped: {dict(drop)}")
    print(f"Markets with a tape: {sum(counts.values())} on {len(days)} trading days ({days[0]} to {days[-1]}) {dict(counts)}")
    print(f"\n{'':<34}{'bets':>6}{'days':>5}{'/day':>6}{'paid':>7}{'won':>6}{'mean c':>8}{'t':>7}{'half 1':>8}{'half 2':>8}"
          f"{'days>0':>10}{'med $':>7}{'$ /day':>9}{'$100/d':>9}")
    test = line("THE TEST: fee 0.05 on every bet", bets, days)
    line("each market's own fee", bets, days, col=5)
    for k in sorted(counts):
        line("  " + k, [b for b in bets if b[1] == k], days)
    for q in sorted({f"{b[0][:4]} Q{(int(b[0][5:7]) + 2) // 3}" for b in bets}):
        line("  " + q, [b for b in bets if f"{b[0][:4]} Q{(int(b[0][5:7]) + 2) // 3}" == q], days)
    for lo, hi in ((0.50, 0.60), (0.60, 0.70), (0.70, 0.80), (0.80, 0.90)):
        line(f"  paid {lo:.2f} to {hi:.2f}", [b for b in bets if lo < b[2] <= hi], days)
    if len(sys.argv) > 3:
        old = [(b[0], b[1], b[2], b[3], b[3] - b[2] - RATE * b[2] * (1 - b[2]), b[4], b[5])
               for b in json.load(open(sys.argv[3]))["favourite"]]
        old_days = sorted({b[0] for b in old})
        line("trial 39's days, fee 0.05", old, old_days)
        line("both trials, fee 0.05", bets + old, days + old_days)
    print("\n'med $' and '$ /day' are the dollars of the fills used; '$100/d' is profit in dollars a day at $100 a market"
          " (or the fill's dollars if smaller). t is clustered by trading day. Halves are halves of the trading days.")
    if test is None or test[4] < 60:
        verdict = "UNDECIDED (fewer than 60 trading days hold a bet)"
    else:
        verdict = "PASS" if test[0] > 0 and test[1] >= 3 and test[2] > 0 and test[3] > 0 else "FAIL"
    print(f"VERDICT by the plan's pass mark (mean > 0, t >= 3, both halves > 0, fee 0.05): {verdict}")
    json.dump(bets, open(OUT + "/bets.json", "w"))


if __name__ == "__main__":
    main()
