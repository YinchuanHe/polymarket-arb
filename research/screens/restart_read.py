"""Screen (idea 48), the reading: what were the quotes left from before an engine stop worth when matching came back, and who got them?
Usage: restart_read.py OUTDIR [HORIZON_SECONDS=600]

Reads books.jsonl and markets.json written by restart_books.py (one read of every best bid and ask about every 20 seconds),
and pulls the taker fills of the same markets from the Data API (/v2/trades) into tape.jsonl: time, YES token, price in YES
terms, shares, whether the taker bought YES. Wallets are not read into the file. Read requests only.

Prints
  - the times: last fill before the stop, last book change, first book change after it, first fill after it
  - the quotes resting at the last read before matching came back that the book HORIZON later was through (a buy at that
    ask could be sold at the later bid, or a sale at that bid bought back at the later ask, fee paid), whether each was
    unchanged since the stop, and the shares taken at that price in the first minute
  - the same sum at later reads on the same horizon: what ordinary drift alone leaves on the books
  - takers' result by how long after the restart they traded, marked at the midpoint HORIZON later, fee paid
The mark is hindsight: nobody knows the later book at the time. Only best quotes were recorded, so depth behind them is not counted.
"""
import collections
import datetime
import json
import os
import sys
import time

import requests

OUT = sys.argv[1]
HORIZON = int(sys.argv[2]) if len(sys.argv) > 2 else 600
markets = {m["yes"]: m for m in json.load(open(f"{OUT}/markets.json"))}
by_condition = {m["condition"]: m for m in markets.values()}


def hm(t):
    return datetime.datetime.fromtimestamp(t, datetime.UTC).strftime("%H:%M:%S")


def fee(token, p):
    return (markets[token]["fee"] or 0) * p * (1 - p)


reads = {}
for line in open(f"{OUT}/books.jsonl"):
    try:
        r = json.loads(line)
    except ValueError:
        continue
    reads.setdefault(r[0], {})[r[1]] = tuple(r[2:])
ts = sorted(reads)

if not os.path.exists(f"{OUT}/tape.jsonl"):
    s = requests.Session()
    s.headers["User-Agent"] = "research-screen/0.1"
    conditions = list(by_condition)
    with open(f"{OUT}/tape.jsonl", "w") as f:
        for i in range(0, len(conditions), 20):
            cursor = None
            while True:
                j = None
                for attempt in range(5):
                    try:
                        r = s.get("https://data-api.polymarket.com/v2/trades", timeout=60, params={
                            "condition": ",".join(conditions[i:i + 20]), "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})})
                        if r.status_code == 200:
                            j = r.json()
                            break
                    except requests.RequestException:
                        pass
                    time.sleep(1 + 2 * attempt)
                data = (j or {}).get("data") or []
                for x in data:
                    if x["timestamp"] < ts[0] or x["condition_id"] not in by_condition:
                        continue
                    yes = x["outcome_index"] == 0
                    f.write(json.dumps([x["timestamp"], by_condition[x["condition_id"]]["yes"], round(x["price"] if yes else 1 - x["price"], 4),
                                        x["size"], (x["side"] == "BUY") == yes]) + "\n")
                cursor = ((j or {}).get("pagination") or {}).get("next_cursor")
                if not data or data[-1]["timestamp"] < ts[0] or not cursor:
                    break
tape = sorted(json.loads(line) for line in open(f"{OUT}/tape.jsonl"))

# the stop: books quiet (under 5% changed) for six reads running; it ends with the longest stretch of reads under 2% changed
changed = []
for a, b in zip(ts, ts[1:]):
    both = [k for k in reads[b] if k in reads[a]]
    changed.append((b, sum(1 for k in both if reads[a][k] != reads[b][k]) / max(len(both), 1)))
quiet_from = next(t for i, (t, share) in enumerate(changed) if all(x[1] < 0.05 for x in changed[i:i + 6]))
best, start = (0, None), None
for t, share in changed + [(ts[-1] + 1, 1.0)]:
    if share < 0.02:
        start = start or t
    else:
        if start and t - start > best[0]:
            best = (t - start, t)
        start = None
books_back = best[1]
last_frozen = max(t for t in ts if t < books_back)
fills_in_stop = [x for x in tape if quiet_from < x[0] < books_back]
last_fill = max((x[0] for x in tape if x[0] <= quiet_from), default=None)
blips = [(t, share) for t, share in changed if quiet_from < t < books_back and share >= 0.05]
first_fill = min(x[0] for x in tape if x[0] >= books_back)
before_matching = max(t for t in ts if t < first_fill)
print(f"reads {hm(ts[0])} to {hm(ts[-1])} UTC, {len(ts)} reads of {len(markets)} markets; horizon {HORIZON} s")
print(f"last fill before the stop {hm(last_fill) if last_fill else '-'}; books quiet from the read of {hm(quiet_from)}; "
      f"fills during the stop {len(fills_in_stop)} (in {len({x[1] for x in fills_in_stop})} markets); "
      f"reads in the stop with over 5% of books changed: {', '.join(f'{hm(t)} ({share:.0%})' for t, share in blips) or 'none'}")
print(f"books change again at the read of {hm(books_back)}; first fill {hm(first_fill)}: "
      f"{first_fill - books_back:.0f} s in which orders could be placed and cancelled and nothing traded")
between = [t for t in ts if books_back <= t <= before_matching]
frozen = reads[last_frozen]
same = sum(1 for k, v in reads[before_matching].items() if frozen.get(k) == v)
same_price = sum(1 for k, v in reads[before_matching].items() if k in frozen and (frozen[k][0], frozen[k][2]) == (v[0], v[2]))
print(f"at the last read before matching ({hm(before_matching)}): {same} of {len(reads[before_matching])} books exactly as frozen, "
      f"{same_price} with the same best prices; {len(fills_in_stop)} fills in the stop; markets gone from the books during the stop: "
      f"{len(set(reads[ts[0]]) - set(frozen))}")
print(f"fills in the first 20 s of matching: {sum(1 for x in tape if first_fill <= x[0] < first_fill + 20)}; "
      f"in the next 100 s: {sum(1 for x in tape if first_fill + 20 <= x[0] < first_fill + 120)}")


def later(t):
    """The read HORIZON after t, or None when the recording ends before it."""
    want = [u for u in ts if u >= t + HORIZON]
    return reads[want[0]] if want else None


def through(t):
    """Best quotes at the read t that the book HORIZON later is through: (dollars, token, side, price, shares, later price, unchanged since the stop)."""
    then = later(t)
    rows = []
    if then is None:
        return None
    for k, b in reads[t].items():
        l, f = then.get(k), frozen.get(k)
        if not l:
            continue
        if b[2] is not None and l[0] is not None and l[0] - b[2] - fee(k, b[2]) > 0:
            rows.append(((l[0] - b[2] - fee(k, b[2])) * b[3], k, "buy", b[2], b[3], l[0], bool(f) and f[2] == b[2]))
        if b[0] is not None and l[2] is not None and b[0] - l[2] - fee(k, b[0]) > 0:
            rows.append(((b[0] - l[2] - fee(k, b[0])) * b[1], k, "sell", b[0], b[1], l[2], bool(f) and f[0] == b[0]))
    return sorted(rows, reverse=True)


rows = through(before_matching)
if rows is None:
    sys.exit(f"the recording ends less than {HORIZON} s after matching came back")
print(f"\nQUOTES AT {hm(before_matching)} THAT THE BOOK {HORIZON} s LATER IS THROUGH: {len(rows)} worth ${sum(r[0] for r in rows):,.0f}; "
      f"unchanged since the stop {sum(1 for r in rows if r[6])} worth ${sum(r[0] for r in rows if r[6]):,.0f}")
taken_fast = 0
for usd, k, side, p, shares, then, old in rows:
    hits = [x for x in tape if x[1] == k and x[0] >= first_fill and abs(x[2] - p) < 1e-9 and x[4] == (side == "buy")]
    first = min((x[0] for x in hits), default=None)
    minute = min(sum(x[3] for x in hits if x[0] < first_fill + 60), shares)
    ten = min(sum(x[3] for x in hits if x[0] < first_fill + 10), shares)
    taken_fast += usd * ten / shares if shares else 0
    if usd >= 1:
        print(f"  ${usd:6.1f} {markets[k]['slug'][:50]:50s} {side:4s} {p:g} x {shares:,.0f} -> {then:g} {'frozen' if old else 'placed after the books came back'}"
              f" | taken in 10 s {ten:,.0f}, in 60 s {minute:,.0f}{', first ' + str(int(first - first_fill)) + ' s' if first else ''}")
print(f"  of the ${sum(r[0] for r in rows):,.0f}, taken at that price within 10 s of the first fill: ${taken_fast:,.0f}")

print("\nTHE SAME SUM AT LATER READS (ordinary drift on the same horizon)")
t = before_matching
while True:
    t = min((u for u in ts if u >= t + 300), default=None)
    if t is None or through(t) is None:
        break
    r = through(t)
    print(f"  {hm(t)}: {len(r)} quotes worth ${sum(x[0] for x in r):,.0f}")


def mark(book):
    if book is None:
        return None
    if book[0] is not None and book[2] is not None:
        return (book[0] + book[2]) / 2
    return book[0] if book[0] is not None else book[2]


print(f"\nTAKERS' RESULT BY TIME AFTER THE FIRST FILL (marked at the midpoint {HORIZON} s later, fee paid)")
windows = [(0, 5), (5, 20), (20, 120), (120, 600), (600, 1800)]
for lo, hi in windows:
    n = usd = gain = 0
    for when, k, p, shares, buy in tape:
        if not first_fill + lo <= when < first_fill + hi:
            continue
        then = later(when)
        m = mark(then.get(k)) if then else None
        if m is None:
            continue
        n += 1
        usd += shares * (p if buy else 1 - p)
        gain += shares * ((m - p if buy else p - m) - fee(k, p))
    print(f"  {lo:4d}-{hi:4d} s: {n:4d} fills, ${usd:9,.0f} paid, result ${gain:8,.1f}" + (f" ({100 * gain / usd:+.1f}%)" if usd else ""))
before = [x for x in tape if x[0] < quiet_from]
n = usd = gain = 0
for when, k, p, shares, buy in before:
    m = mark(reads[min((u for u in ts if u >= when + 120), default=ts[-1])].get(k))
    if m is None:
        continue
    n += 1
    usd += shares * (p if buy else 1 - p)
    gain += shares * ((m - p if buy else p - m) - fee(k, p))
print(f"  before the stop, marked 120 s later (the recording has no longer horizon there): {n} fills, ${usd:,.0f} paid, result ${gain:,.1f}")
