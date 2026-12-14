"""Screen (idea 50): a note is in the public feed when it is queued, some seconds before it is posted on chain, and
one text goes to the markets of an event one after another. Is the old book of a market still there to be taken
while the text is already public, and does anyone take it?
Usage: clarification_queue.py CLARDIR      (CLARDIR holds feed.json and sample.json written by clarifications.py)

The feed poll of 2026-12-14 (clarification_feed.py) first saw notes within a second of their "queuedAt" and 1.5 to
5.7 seconds before their "txTimestamp", and saw one text reach nine markets of one event over 62 seconds.
For every sampled market priced 2c to 98c before the post whose midpoint stood more than 5c away a day later, this
pulls the taker fills from two minutes before the text was first queued on any market of the event to one minute
after the market's own post, and puts each in one of: before the text was public anywhere, public on another
market of the event but not yet queued here, queued here and not yet posted, and the seconds after the post.
Fills are stamped to the second, so the second of the first queue and the second of the post stand on their own.
For each part: taker dollars, dollars a second, the share of them on the side the price went to, and what those
takers paid below the one-day midpoint (hindsight, before fees). Read requests only; wallets are not read.
"""
import collections
import datetime as dt
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

OUT = sys.argv[1]
G, DATA, PAGES = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com/v2", 8
s = requests.Session()
s.headers["User-Agent"] = "research-screen/0.1"


def get(url, params):
    for attempt in range(4):
        try:
            r = s.get(url, params=params, timeout=60)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (400, 404, 410):
                return None
        except requests.RequestException:
            pass
        time.sleep(1 + 2 * attempt)
    return None


def ts(x):
    m = re.match(r"(.*\.\d{1,6})\d*Z$", x)
    return dt.datetime.fromisoformat((m.group(1) + "Z" if m else x).replace("Z", "+00:00")).timestamp()


feed = {r["id"]: r for r in json.load(open(f"{OUT}/feed.json"))}
rows = [r for r in json.load(open(f"{OUT}/sample.json")) if r["pre"] is not None and 0.02 < r["pre"] < 0.98 and r["p1d"] is not None
        and abs(r["p1d"] - r["pre"]) > .05 and r["tape_reached"] and feed.get(r["id"], {}).get("queuedAt")]
first = collections.defaultdict(lambda: 9e18)          # when a text was first queued on any market of an event
for f in feed.values():
    if f.get("queuedAt"):
        first[f["content"], f["eventId"]] = min(first[f["content"], f["eventId"]], ts(f["queuedAt"]))
for r in rows:
    r["first"] = first[feed[r["id"]]["content"], feed[r["id"]]["eventId"]]
cond = {m["slug"]: m["conditionId"] for i in range(0, len(rows), 20) for closed in ("false", "true")
        for m in get(G + "/markets", [("slug", r["market"]) for r in rows[i:i + 20]] + [("limit", 100), ("closed", closed)]) or []}


def one(r):
    out, cursor = [], None
    for _ in range(PAGES):
        j = get(DATA + "/trades", {"condition": cond.get(r["market"]), "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})}) or {}
        d = j.get("data") or []
        out += [x for x in d if r["first"] - 121 <= x["timestamp"] < r["t0"] + 60]
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not d or d[-1]["timestamp"] < r["first"] - 121 or not cursor:
            break
    return r, out


with ThreadPoolExecutor(8) as ex:
    got = list(ex.map(one, rows))

PARTS = ("120 to 30 s before the first queue", "30 s before the first queue", "the second of the first queue", "public elsewhere, not queued here",
         "queued here, not yet posted", "the second of the post", "1 to 5 s after the post", "5 to 30 s after the post", "30 to 60 s after the post")
bins = collections.defaultdict(lambda: [0.0, 0.0, 0.0, 0.0, set(), 0.0])   # dollars, winning-side dollars, shares, shares x gap, markets, seconds
cases, left_out, waits = [], 0, []
slow = {False: [0, 0, 0.0, 0.0], True: [0, 0, 0.0, 0.0]}     # queue to post over 20 s or not: markets, with a fill, taker dollars, hindsight dollars
for r, fills in got:
    f = feed[r["id"]]
    a, q, t = int(r["first"]), int(ts(f["queuedAt"])), int(r["t0"])
    if t - a > 600:                   # a text that came back to an event later is another note; counted and left out
        left_out += 1
        continue
    waits.append(q - a)
    up = r["p1d"] > r["pre"]
    span = dict(zip(PARTS, (90, 30, 1, max(q - a - 1, 0), max(t - max(q, a + 1), 0), 1 if t > a else 0, 4, 25, 30)))
    for k, v in span.items():
        bins[k][5] += v
    mine, g = 0.0, slow[t - q > 20]
    g[0] += 1
    g[1] += any(max(q, a + 1) <= x["timestamp"] < t for x in fills)
    for x in fills:
        sec = x["timestamp"]
        if sec < a - 120 or sec >= t + 60:
            continue
        k = (PARTS[0] if sec < a - 30 else PARTS[1] if sec < a else PARTS[2] if sec == a else PARTS[3] if sec < q else PARTS[4] if sec < t
             else PARTS[5] if sec == t else PARTS[6] if sec < t + 5 else PARTS[7] if sec < t + 30 else PARTS[8])
        yes = x["price"] if x.get("outcome_index") == 0 else 1 - x["price"]
        with_move = (x["side"] == "BUY") == ((x.get("outcome_index") == 0) == up)
        usd, b = x["size"] * x["price"], bins[k]
        g[2] += usd if k == PARTS[4] else 0
        b[0] += usd
        b[4].add(r["market"])
        if with_move:
            b[1] += usd
            b[2] += x["size"]
            b[3] += x["size"] * (r["p1d"] - yes) * (1 if up else -1)
            if k in PARTS[3:5]:
                mine += x["size"] * (r["p1d"] - yes) * (1 if up else -1)
            g[3] += x["size"] * (r["p1d"] - yes) * (1 if up else -1) if k == PARTS[4] else 0
    if mine:
        cases.append((mine, r["market"], q - a, t - q, r["pre"], r["p1d"], bool(r["clearBook"])))

waits.sort()
lag = sorted(int(r["t0"]) - int(ts(feed[r["id"]]["queuedAt"])) for r, _ in got)
days = (max(r["t0"] for r in rows) - min(r["t0"] for r in rows)) / 86400
lines = [f"markets {len(rows)} over {days:.0f} days (priced 2c to 98c before the post, over 5c away a day later); left out, text first queued over 600 s before: {left_out}",
         f"queue to post on the same market, whole seconds: median {lag[len(lag) // 2]}, shortest {lag[0]}, longest {lag[-1]}",
         f"first queue of the text in the event to the queue here, seconds: median {waits[len(waits) // 2]}, 75th {waits[len(waits) * 3 // 4]}, "
         f"90th {waits[len(waits) * 9 // 10]}, longest {waits[-1]}; markets that were not first: {sum(w > 0 for w in waits)}"]
for k in PARTS:
    b = bins[k]
    lines.append(f"{k:>34}: ${b[0]:>8.0f} taker dollars in {len(b[4]):>3} markets, ${b[0] / b[5] if b[5] else 0:>6.1f} a second | "
                 f"{100 * b[1] / b[0] if b[0] else 0:3.0f}% on the side the price went to, {100 * b[3] / b[2] if b[2] else 0:5.1f}c a share below the 1-day "
                 f"midpoint, ${b[3]:>7.0f} in all")
for k, name in ((False, "20 s or less"), (True, "over 20 s")):
    g = slow[k]
    lines.append(f"queued here, not yet posted, where queue to post took {name}: {g[0]} markets, {g[1]} with a taker fill, ${g[2]:.0f} taker dollars, "
                 f"${g[3]:.0f} below the 1-day midpoint on the side the price went to")
lines.append("largest cases while the text was public and the market not yet posted (hindsight dollars, market, seconds first queue to queue here, "
             "queue to post, price before, a day later, book cleared):")
for c in sorted(cases, reverse=True)[:10]:
    lines.append(f"  ${c[0]:>6.0f}  {c[1][:58]}  {c[2]} s  {c[3]} s  {c[4]:.3f} -> {c[5]:.3f}  {c[6]}")
print("\n".join(lines))
open(f"{OUT}/queue.txt", "w").write("\n".join(lines) + "\n")
