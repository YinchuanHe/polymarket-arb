"""Screen (idea 11): do makers keep more of the spread at some hours of the day, and is there flow in those hours?
Reads public Gamma /events (the open markets with the most volume in the last 24 hours), the Data API /v2/trades (taker
fills) and /v2/prices-history (one-minute midpoints). Read requests only; wallets are not read into any file.

  hour_markout.py OUTDIR pull [N=150]   markets, fills and midpoints since the new matching engine -> markets.json, tape.jsonl, mids.json
  hour_markout.py OUTDIR report         the table by UTC hour -> report.txt

Markets: the N most traded open markets by volume24hr whose YES price is now between 10c and 90c, without crypto up/down
markets and without sports game markets (anything with a game start time: in-play cannot be told apart on the tape).
Only fills after 2026-12-14 08:08 UTC (the new matching engine) are read, at most PAGES pages of 500 a market.
Everything is in YES terms. sign = +1 when the taker bought YES. Midpoint at a time = the last one-minute bucket that
starts at or before it (none if that is over 15 minutes old). For a fill at time t and YES price P:
  half-spread paid = sign x (P - midpoint at t - 60 s);  maker markout = sign x (P - midpoint at t + 5 or 30 minutes).
Cents a share are dollar-weighted (weight = what the taker paid or got; a cheap token weighs little). t-statistics are for
that weighted mean with clusters of one market on one UTC day. Makers' dollars = shares x markout summed, the money itself. Makers pay no fee; the taker's fee is not in these numbers.
"""
import bisect, collections, datetime as dt, json, math, sys, time
from concurrent.futures import ThreadPoolExecutor
import requests

OUT, MODE = sys.argv[1], sys.argv[2]
G, DATA, PAGES = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com/v2", 120
ENGINE = int(dt.datetime(2026, 12, 14, 8, 8, tzinfo=dt.timezone.utc).timestamp())
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"


def get(url, params=None):
    for a in range(5):
        try:
            r = s.get(url, params=params, timeout=60)
            if r.status_code == 200: return r.json()
            if r.status_code in (400, 404): return None
        except requests.RequestException: pass
        time.sleep(1 + 2 * a)
    return None


if MODE == "pull":
    n, now, found = int(sys.argv[3]) if len(sys.argv) > 3 else 150, int(time.time()), {}
    for off in range(0, 500, 100):
        for e in get(G + "/events", {"closed": "false", "limit": 100, "offset": off, "order": "volume24hr", "ascending": "false"}) or []:
            tags = {t.get("slug") for t in e.get("tags") or []}
            for m in e.get("markets") or []:
                try: p = float(json.loads(m["outcomePrices"])[0])
                except (KeyError, ValueError, IndexError): continue
                slug = m["slug"]
                if m.get("closed") or not 0.1 <= p <= 0.9 or "updown" in slug or "up-or-down" in slug or m.get("gameStartTime") or m.get("sportsMarketType"): continue
                kind = "crypto" if tags & {"crypto", "crypto-prices", "bitcoin", "ethereum"} else "sports" if "sports" in tags else "other"
                found[m["conditionId"]] = {"condition": m["conditionId"], "slug": slug, "yes": json.loads(m["clobTokenIds"])[0], "v24": m.get("volume24hr") or 0, "kind": kind,
                                           "fee": (m.get("feeSchedule") or {}).get("rate", 0) if m.get("feesEnabled") else 0, "rewards": bool(m.get("clobRewards"))}
    markets = sorted(found.values(), key=lambda m: -m["v24"])[:n]
    json.dump({"read": now, "markets": markets}, open(f"{OUT}/markets.json", "w")); print("markets", len(markets), "of", len(found), "| lowest volume24hr", round(markets[-1]["v24"]), flush=True)
    def one(i):
        m, fills, cursor, reached = markets[i], [], None, False
        for _ in range(PAGES):
            j = get(DATA + "/trades", {"condition": m["condition"], "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})}) or {}
            d = j.get("data") or []; cursor = (j.get("pagination") or {}).get("next_cursor")
            for x in d:
                yes = x["outcome_index"] == 0
                if x["timestamp"] >= ENGINE: fills.append([x["timestamp"], i, round(x["price"] if yes else 1 - x["price"], 4), x["size"], (x["side"] == "BUY") == yes, x["price"]])
            if not d or d[-1]["timestamp"] < ENGINE or not cursor: reached = True; break
        mids, t = {}, ENGINE - 3600
        while t < now:
            for x in (get(DATA + "/prices-history", {"token_id": m["yes"], "start": t, "end": t + 4800 * 60, "bucket_seconds": 60, "limit": 5000}) or {}).get("data") or []:
                if x.get("resolution_seconds") == 60: mids[x["timestamp"]] = x["price"]
            t += 4800 * 60
        return i, fills, sorted(mids.items()), reached
    mids, reached = {}, 0
    with ThreadPoolExecutor(8) as ex, open(f"{OUT}/tape.jsonl", "w") as f:
        for i, fills, mid, ok in ex.map(one, range(len(markets))):
            mids[i] = mid; reached += ok
            for x in fills: f.write(json.dumps(x) + "\n")
    json.dump(mids, open(f"{OUT}/mids.json", "w")); print("tape reached back to the engine change for", reached, "of", len(markets), "markets")

elif MODE == "report":
    meta = json.load(open(f"{OUT}/markets.json")); markets, now = meta["markets"], meta["read"]
    mids = {int(k): ([t for t, _ in v], [p for _, p in v]) for k, v in json.load(open(f"{OUT}/mids.json")).items()}
    lines = []
    def say(*a): lines.append(" ".join(str(x) for x in a)); print(lines[-1])
    def mid(i, t):
        ts_, ps = mids[i]; k = bisect.bisect_right(ts_, t) - 1
        return ps[k] if k >= 0 and t - ts_[k] <= 900 else None
    rows, skipped = [], 0
    for line in open(f"{OUT}/tape.jsonl"):
        t, i, p, size, buy, token_price = json.loads(line)
        if t > now - 1800: continue
        before, m5, m30 = mid(i, t - 60), mid(i, t + 300), mid(i, t + 1800)
        if None in (before, m5, m30): skipped += 1; continue
        sign = 1 if buy else -1
        rows.append({"t": t, "i": i, "hour": t % 86400 // 3600, "day": t // 86400, "usd": size * token_price, "size": size, "kind": markets[i]["kind"],
                     "half": sign * (p - before), "m5": sign * (p - m5), "m30": sign * (p - m30)})
    days = (now - 1800 - ENGINE) / 86400
    say(f"markets {len(markets)} (crypto prices {sum(m['kind'] == 'crypto' for m in markets)}, sports futures {sum(m['kind'] == 'sports' for m in markets)}, other {sum(m['kind'] == 'other' for m in markets)}; "
        f"with a taker fee {sum(m['fee'] > 0 for m in markets)}, in a reward programme {sum(m['rewards'] for m in markets)}); "
        f"fills used {len(rows)}, left out for no midpoint within 15 minutes {skipped}; {days:.1f} days from 2026-12-14 08:08 UTC, all on the new engine")
    def stat(rs, key):
        """Dollar-weighted mean in cents a share and its t-statistic with clusters of one market on one day."""
        w = sum(r["usd"] for r in rs)
        if not w: return 0.0, float("nan")
        mean, per = sum(r["usd"] * r[key] for r in rs) / w, collections.defaultdict(float)
        for r in rs: per[(r["i"], r["day"])] += r["usd"] * (r[key] - mean)
        n = len(per)
        se = math.sqrt(n / (n - 1) * sum(v * v for v in per.values())) / w if n > 1 else float("nan")
        return 100 * mean, mean / se if se else float("nan")
    def line(name, rs, days=days):
        if not rs: return say(f"  {name:22s} no fills")
        per = collections.defaultdict(float)
        for r in rs: per[r["i"]] += r["usd"]
        usd, (h, _), (a, ta), (b, tb) = sum(per.values()), stat(rs, "half"), stat(rs, "m5"), stat(rs, "m30")
        say(f"  {name:22s} fills {len(rs):6d} markets {len(per):3d} | taker ${usd / days:9,.0f} a day, largest market {max(per.values()) / usd:4.0%} | half-spread paid {h:+5.2f}c | "
            f"makers after 5 min {a:+5.2f}c (t {ta:+5.2f}), after 30 min {b:+5.2f}c (t {tb:+5.2f}) | makers' dollars a day at 30 min ${sum(r['size'] * r['m30'] for r in rs) / days:+8,.0f} = {100 * sum(r['size'] * r['m30'] for r in rs) / sum(r['size'] for r in rs):+5.2f}c a share traded")
    say("\nALL HOURS"); line("all", rows)
    for kind in ("crypto", "sports", "other"): line(kind, [r for r in rows if r["kind"] == kind])
    top = max(range(len(markets)), key=lambda i: sum(r["usd"] for r in rows if r["i"] == i))
    line("without largest market", [r for r in rows if r["i"] != top])
    for title, pick in (("BY UTC HOUR OF THE FILL, all markets", lambda r: True), ("BY UTC HOUR, markets that are not crypto prices", lambda r: r["kind"] != "crypto")):
        say("\n" + title)
        for h in range(24): line(f"{h:02d}:00", [r for r in rows if r["hour"] == h and pick(r)])
        say("  blocks of six hours")
        for h in range(0, 24, 6): line(f"{h:02d}:00-{h + 6:02d}:00", [r for r in rows if h <= r["hour"] < h + 6 and pick(r)])
    say("\nDOES THE BEST BLOCK REPEAT? the six-hour block (any start hour) with the best 30-minute markout in the first half of the days, read again in the second half")
    cut = sorted(r["day"] for r in rows)[len(rows) // 2]
    first, second = [r for r in rows if r["day"] < cut], [r for r in rows if r["day"] >= cut]
    block = lambda rs, h: [r for r in rs if (r["hour"] - h) % 24 < 6]
    best = max(range(24), key=lambda h: stat(block(first, h), "m30")[0])
    say(f"  first half = days before {dt.datetime.fromtimestamp(cut * 86400, dt.timezone.utc):%Y-%m-%d}; best block starts {best:02d}:00 UTC")
    d1 = (cut * 86400 - ENGINE) / 86400; d2 = days - d1
    line("best block, first half", block(first, best), d1); line("same block, second half", block(second, best), d2)
    line("other hours, first half", [r for r in first if (r["hour"] - best) % 24 >= 6], d1); line("other hours, second", [r for r in second if (r["hour"] - best) % 24 >= 6], d2)
    a, b = [stat([r for r in first if r["hour"] == h], "m30")[0] for h in range(24)], [stat([r for r in second if r["hour"] == h], "m30")[0] for h in range(24)]
    rank = lambda v: [sorted(v).index(x) for x in v]
    ra, rb = rank(a), rank(b); ma = sum(ra) / 24
    say(f"  rank correlation of the 24 hourly 30-minute markouts between the two halves: {sum((x - ma) * (y - ma) for x, y in zip(ra, rb)) / sum((x - ma) ** 2 for x in ra):+.2f}")
    open(f"{OUT}/report.txt", "w").write("\n".join(lines) + "\n")
