"""Screen (idea 64): reward pools that are large against the volume of their market.
Usage: pool_vs_volume.py OUTDIR [DAYS=10]     (read requests only; the reward list takes about five minutes to page)
Writes pool_vs_volume.json (one row a kept market) and pool_vs_volume.txt (what is printed) into OUTDIR.

Reads
  - CLOB /rewards/markets/multi: every market with a reward running today (rate a day, band, minimum size)
  - Gamma /markets?condition_ids=: acceptingOrders, enableOrderBook, closed, volume24hr, fee, event (the family)
  - CLOB POST /books: ONE snapshot of each kept market's Yes book (rewards are sampled every minute; this is one minute)
  - Data API /v2/trades takerOnly: the taker fills of the kept markets over the last DAYS days
  - Data API /v2/prices-history: hourly midpoints, to mark each fill one day later (fills under a day old: at the midpoint now)
Kept: pool >= $5 a day and pool >= 20% of volume24hr.
Score (docs.polymarket.com liquidity rewards): ((v - s) / v)^2 x shares for orders of the minimum size within v of the
midpoint; between 10c and 90c one side alone scores a third, outside it both sides are needed. The others are credited
with the most the book could score, so our share is a floor for this snapshot. Our quote: $50 a side at 1c and at half the
band (nothing if $50 is under the minimum size); and $1,000 in minimum-size two-sided quotes at half the band over the
20 markets that pay most per dollar, once over every band and once over bands where somebody already scores (an earlier
screen saw the listed rate of an empty band fall from $40 to $5 within hours of makers arriving, so a pool on an empty band
is a listing, not pay). Pay is the formula's, before fills: an earlier paper run kept 48.5% of it.
Markout is the makers': (midpoint a day later - fill price) x shares, signed for the resting side. No wallets are read."""
import sys, json, re, time, collections, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import requests

OUT = sys.argv[1]; DAYS = int(sys.argv[2]) if len(sys.argv) > 2 else 10
G, C, D = "https://gamma-api.polymarket.com", "https://clob.polymarket.com", "https://data-api.polymarket.com/v2"
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
NOW = dt.datetime.now(dt.timezone.utc); TODAY = f"{NOW:%Y-%m-%d}"; T1 = int(NOW.timestamp()); T0 = T1 - DAYS * 86400
lines = []
def say(x=""): lines.append(x); print(x, flush=True)
def get(url, params=None, post=None):
    for a in range(5):
        try:
            r = s.post(url, json=post, timeout=90) if post is not None else s.get(url, params=params, timeout=90)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None
MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december"
def family(slug): return re.sub(r"-\d+$", "", re.sub(rf"-(in|on|by|of|end-of|before)?-?({MONTHS})\b.*$", "", slug))
def score(rows, mid, v, least): return sum(((v - abs(p - mid)) / v) ** 2 * n for p, n in rows if n >= least and abs(p - mid) < v - 1e-9)
def both(q1, q2, mid): return (2 * min(q1, q2) + max(q1, q2)) / 3 if 0.10 <= mid <= 0.90 else min(q1, q2)

# 1. every reward running today, kept when the pool is large against the day's volume
listed, cursor, n_listed = [], None, 0
while True:
    j = get(C + "/rewards/markets/multi", {"page_size": 500, **({"next_cursor": cursor} if cursor else {})}) or {}
    for x in j.get("data") or []:
        n_listed += 1
        rate = sum(float(c.get("rate_per_day") or 0) for c in x.get("rewards_config") or [] if (c.get("start_date") or "0") <= TODAY <= (c.get("end_date") or "9"))
        if rate > 0 and len(x.get("tokens") or []) == 2:
            listed.append({"cid": x["condition_id"], "slug": x["market_slug"], "event": x.get("event_slug") or "", "rate": rate, "min": float(x["rewards_min_size"]),
                           "v": float(x["rewards_max_spread"]) / 100, "yes": x["tokens"][0]["token_id"], "no": x["tokens"][1]["token_id"], "vol_list": float(x.get("volume_24hr") or 0)})
    cursor = j.get("next_cursor")
    if not j.get("data") or cursor in (None, "LTE="): break
say(f"Read {NOW:%Y-%m-%d %H:%M} UTC. Reward list: {n_listed} markets, {len(listed)} with a reward running today, ${sum(r['rate'] for r in listed):,.0f} a day in all.")
cand = {r["cid"]: r for r in listed if r["rate"] >= 5 and r["rate"] >= 0.2 * r["vol_list"]}
for i in range(0, len(cand), 50):
    for m in get(G + "/markets", [("condition_ids", c) for c in list(cand)[i:i + 50]] + [("limit", 100)]) or []:
        r = cand.get(m["conditionId"])
        if r: r.update(seen=True, open=bool(m.get("acceptingOrders")) and bool(m.get("enableOrderBook")) and not m.get("closed"), vol=float(m.get("volume24hr") or 0),
                       fee=float((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0.0, end=m.get("endDate") or "",
                       gamma_rate=sum(float(c.get("rewardsDailyRate") or 0) for c in m.get("clobRewards") or []))
rows = [r for r in cand.values() if r.get("seen") and r["rate"] >= 0.2 * r["vol"]]
say(f"Pool >= $5 a day and >= 20% of volume24hr: {len(rows)} markets, pool ${sum(r['rate'] for r in rows):,.0f} a day on volume ${sum(r['vol'] for r in rows):,.0f} a day "
    f"({len(cand) - len(rows)} dropped: not found on Gamma, or Gamma's volume is higher). Gamma lists ${sum(r['gamma_rate'] for r in rows):,.0f} a day for the same markets.")
shut = [r for r in rows if not r["open"]]
say(f"  not accepting orders (or closed, or no order book): {len(shut)} markets, pool ${sum(r['rate'] for r in shut):,.0f} a day")

# 2. one book a market: who rests inside the band, and what the formula pays a small quote
live = [r for r in rows if r["open"]]; books = {}
for i in range(0, len(live), 300):
    for b in get(C + "/books", post=[{"token_id": r["yes"]} for r in live[i:i + 300]]) or []: books[b["asset_id"]] = b
for r in live:
    b = books.get(r["yes"]) or {}; v, least = r["v"], r["min"]
    bids = [(float(x["price"]), float(x["size"])) for x in b.get("bids") or []]; asks = [(float(x["price"]), float(x["size"])) for x in b.get("asks") or []]
    qb, qa = [p for p, n in bids if n >= least], [p for p, n in asks if n >= least]       # the midpoint the programme uses: best quotes of the minimum size
    r["two_sided"] = bool(qb and qa and v > 0)
    if not r["two_sided"]: continue
    bb, ba = max(qb), min(qa); mid = (bb + ba) / 2
    r.update(bid=bb, ask=ba, mid=mid, spread=ba - bb, usd_bids=sum(p * n for p, n in bids if mid - p < v), usd_asks=sum((1 - p) * n for p, n in asks if p - mid < v))
    others = both(score(bids, mid, v, least), score(asks, mid, v, least), mid); r["others"] = others
    def pay(d, usd=None):                                   # usd a side, or the minimum size when usd is None; returns (pay a day, dollars tied up)
        lo, hi = max(mid - d, 0.001), min(mid + d, 0.999); n1, n2 = (usd / lo, usd / (1 - hi)) if usd else (least, least)
        ours = both(score([(lo, n1)], mid, v, least), score([(hi, n2)], mid, v, least), mid)
        return (r["rate"] * ours / (ours + others) if ours else 0.0), n1 * lo + n2 * (1 - hi)
    r["pay_1c"], r["pay_half"] = pay(min(0.01, v / 2), 50)[0], pay(v / 2, 50)[0]; r["pay_min"], r["cost_min"] = pay(v / 2)
ok = [r for r in live if r["two_sided"]]; none = [r for r in live if not r["two_sided"]]
say(f"  accepting orders but no two-sided book of the minimum size: {len(none)} markets, pool ${sum(r['rate'] for r in none):,.0f} a day")
say(f"  accepting orders with a two-sided book: {len(ok)} markets, pool ${sum(r['rate'] for r in ok):,.0f} a day, volume ${sum(r['vol'] for r in ok):,.0f} a day; "
    f"resting in band ${sum(r['usd_bids'] for r in ok):,.0f} bids + ${sum(r['usd_asks'] for r in ok):,.0f} asks = pool ${1000 * sum(r['rate'] for r in ok) / max(1, sum(r['usd_bids'] + r['usd_asks'] for r in ok)):.2f} a day per $1,000 resting")
med = lambda xs: sorted(xs)[len(xs) // 2] if xs else float("nan")
say(f"  median market: pool ${med([r['rate'] for r in ok]):.0f}, band {100 * med([r['v'] for r in ok]):.1f}c, spread {100 * med([r['spread'] for r in ok]):.1f}c, minimum {med([r['min'] for r in ok]):.0f} shares, "
    f"${med([r['usd_bids'] + r['usd_asks'] for r in ok]):,.0f} resting in band; $50 a side is under the minimum size in {sum(r['pay_half'] == 0 for r in ok)} markets; taker fee on {sum(r['fee'] > 0 for r in ok)}")
say(f"  $50 a side in every one (${100 * len(ok):,} tied up): ${sum(r['pay_1c'] for r in ok):,.0f} a day at 1c, ${sum(r['pay_half'] for r in ok):,.0f} a day at half the band, by the formula")
def pick(g):
    best, left = [], 1000.0
    for r in sorted(g, key=lambda r: -r["pay_min"] / r["cost_min"]):
        if r["cost_min"] <= left and len(best) < 20: best.append(r); left -= r["cost_min"]
    return best

# 3. the cost side: taker fills of the two-sided markets over DAYS days, marked a day later
by_cid = {r["cid"]: r for r in ok}
def tape(cids):
    got, cursor = [], None
    while True:
        j = get(D + "/trades", {"condition": ",".join(cids), "limit": 500, "takerOnly": "true", "_": T1, **({"cursor": cursor} if cursor else {})}) or {}
        data = j.get("data") or []
        for x in data:      # in Yes terms: time, market, price, shares, whether the taker bought Yes
            yes = x["outcome_index"] == 0
            if x["timestamp"] >= T0: got.append((x["timestamp"], x["condition_id"], x["price"] if yes else 1 - x["price"], x["size"], (x["side"] == "BUY") == yes))
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not data or data[-1]["timestamp"] < T0 or not cursor: return got
def mids(r):
    h = (get(D + "/prices-history", {"token_id": r["yes"], "start": T0, "end": T1, "bucket_seconds": 3600, "limit": 5000}) or {}).get("data") or []
    return r["cid"], sorted((x["timestamp"], x["price"]) for x in h)
with ThreadPoolExecutor(6) as ex:
    fills = [f for part in ex.map(tape, [list(by_cid)[i:i + 20] for i in range(0, len(by_cid), 20)]) for f in part]
    hist = dict(ex.map(mids, [by_cid[c] for c in {f[1] for f in fills}]))
for r in ok: r.update(taker_usd=0.0, fills=0, mark_day=0.0, usd_day=0.0, mark_now=0.0, usd_now=0.0, n_day=0, n_lost=0)
for t, cid, p, n, bought in fills:
    r = by_cid[cid]; usd = (p if bought else 1 - p) * n; r["taker_usd"] += usd; r["fills"] += 1; sign = -1 if bought else 1     # the maker sold Yes when the taker bought it
    later = next((q for u, q in hist.get(cid) or [] if u >= t + 86400), None) if t + 86400 <= T1 else None
    if later is not None: r["mark_day"] += sign * (later - p) * n; r["usd_day"] += usd; r["n_day"] += 1; r["n_lost"] += sign * (later - p) < 0
    elif t + 86400 > T1: r["mark_now"] += sign * (r["mid"] - p) * n; r["usd_now"] += usd
def cost(g, name):
    u, ud, un = sum(r["taker_usd"] for r in g), sum(r["usd_day"] for r in g), sum(r["usd_now"] for r in g); top = max((r["taker_usd"] for r in g), default=0)
    say(f"  {name}: {sum(r['fills'] for r in g)} taker fills in {sum(r['fills'] > 0 for r in g)} of {len(g)} markets, ${u:,.0f} = ${u / DAYS:,.0f} a day (largest market {top / max(u, 1):.0%}); "
        f"makers' markout a day later ${sum(r['mark_day'] for r in g):+,.0f} on ${ud:,.0f} ({100 * sum(r['mark_day'] for r in g) / max(ud, 1):+.1f}%, makers behind on {sum(r['n_lost'] for r in g) / max(sum(r['n_day'] for r in g), 1):.0%} of fills, worst market ${min((r['mark_day'] for r in g), default=0):+,.0f}); "
        f"fills under a day old, at the midpoint now ${sum(r['mark_now'] for r in g):+,.0f} on ${un:,.0f}")
say(); say(f"Taker tape of the {len(ok)} two-sided markets, last {DAYS} days (a market younger than that has only its own days):")
cost(ok, "all"); cost([r for r in ok if r["fee"] > 0], "with a taker fee"); cost([r for r in ok if not r["fee"]], "no fee")
empty, shared = [r for r in ok if not r["others"]], [r for r in ok if r["others"]]
for name, g in (("bands where nobody scores now", empty), ("bands where somebody scores", shared)):
    say(f"  {name}: {len(g)} markets, pool ${sum(r['rate'] for r in g):,.0f} a day, ${sum(r['usd_bids'] + r['usd_asks'] for r in g):,.0f} resting in band, volume24hr ${sum(r['vol'] for r in g):,.0f}; $50 a side in each (${100 * len(g):,}): ${sum(r['pay_1c'] for r in g):,.0f} a day at 1c, ${sum(r['pay_half'] for r in g):,.0f} at half the band"); cost(g, "  their tape")

# 4. by family, and the $1,000 account
fam = collections.defaultdict(list)
for r in ok: fam[family(r["event"])].append(r)
tot = sum(r["pay_half"] for r in ok) or 1
say(); say(f"By family ({len(fam)} families; the 25 with the most formula pay for $50 a side at half the band):")
say(f"  {'family':<52} {'mkts':>4} {'pool':>6} {'vol24':>7} {'$in band':>9} {'pay@1c':>7} {'pay@half':>8} {'share':>5} {'taker$/d':>8} {'markout':>8}")
for k, g in sorted(fam.items(), key=lambda kv: -sum(r["pay_half"] for r in kv[1]))[:25]:
    say(f"  {k[:52]:<52} {len(g):>4} {sum(r['rate'] for r in g):>6,.0f} {sum(r['vol'] for r in g):>7,.0f} {sum(r['usd_bids'] + r['usd_asks'] for r in g):>9,.0f} {sum(r['pay_1c'] for r in g):>7.1f} "
        f"{sum(r['pay_half'] for r in g):>8.1f} {sum(r['pay_half'] for r in g) / tot:>5.0%} {sum(r['taker_usd'] for r in g) / DAYS:>8,.0f} {sum(r['mark_day'] + r['mark_now'] for r in g):>+8,.0f}")
for name, best in (("every band", pick(ok)), ("only bands where somebody already scores", pick(shared))):
    say(); say(f"$1,000 in minimum-size two-sided quotes at half the band, the {len(best)} markets that pay most per dollar, {name} (${sum(r['cost_min'] for r in best):,.0f} tied up):")
    say(f"  {'market':<60} {'pool':>5} {'band':>5} {'min':>4} {'bid':>6} {'ask':>6} {'$in band':>8} {'cost':>5} {'pay/d':>6} {'vol24':>6} {'taker$/d':>8} {'markout':>8}")
    for r in best:
        say(f"  {r['slug'][:60]:<60} {r['rate']:>5.0f} {100 * r['v']:>4.1f}c {r['min']:>4.0f} {r['bid']:>6.3f} {r['ask']:>6.3f} {r['usd_bids'] + r['usd_asks']:>8,.0f} {r['cost_min']:>5.0f} {r['pay_min']:>6.2f} "
            f"{r['vol']:>6,.0f} {r['taker_usd'] / DAYS:>8,.0f} {r['mark_day'] + r['mark_now']:>+8,.0f}")
    pay = sum(r["pay_min"] for r in best); bf = collections.Counter()
    for r in best: bf[family(r["event"])] += r["pay_min"]
    say(f"  formula pay ${pay:,.2f} a day (48.5% of it: ${0.485 * pay:,.2f}); largest family {bf.most_common(1)[0][0][:40]} {bf.most_common(1)[0][1] / max(pay, 1e-9):.0%} of it; "
        f"largest market {max(r['pay_min'] for r in best) / max(pay, 1e-9):.0%}; pools on bands nobody else is in: ${sum(r['rate'] for r in best if not r['others']):,.0f} of ${sum(r['rate'] for r in best):,.0f}")
    cost(best, "their tape")
json.dump({"at": NOW.isoformat(), "days": DAYS, "rows": rows}, open(OUT + "/pool_vs_volume.json", "w"))
open(OUT + "/pool_vs_volume.txt", "w").write("\n".join(lines) + "\n")
