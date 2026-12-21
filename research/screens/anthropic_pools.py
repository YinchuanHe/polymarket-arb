"""Screen (idea 65): quoting the Anthropic markets (revenue, customers, guidance, valuation, model releases) for their reward pool.
Usage: anthropic_pools.py OUTDIR [DAYS=10]     (read requests only; writes anthropic_pools.json and anthropic_pools.txt)

Reads
  - Gamma /public-search for "Anthropic", "Anthropic revenue", "Claude", open and closed: events whose slug names anthropic or
    claude (the 15-minute and hourly up/down events and the many-company events are left out). Groups: kpi (revenue,
    customers, guidance), valuation (valuation, market cap), release (released, debut), other.
  - CLOB POST /books: ONE snapshot of each open rewarded market's Yes book
  - Data API /v2/trades takerOnly over the last DAYS days, and /v2/prices-history hourly midpoints to mark each fill a day
    later (fills under a day old: at the midpoint now); for closed kpi events, every taker fill held to settlement.
Score and pay as in pool_vs_volume.py: ((v - s) / v)^2 x shares for orders of the minimum size within v of the midpoint;
the others get the most the book could score, so our share is a floor for this snapshot. Our quote: $50 a side at 1c and
at half the band; and $1,000 in minimum-size two-sided quotes at half the band where they pay most per dollar.
Markout is the makers': (later midpoint or settlement - fill price) x shares, signed for the resting side. No wallets are read."""
import sys, json, re, time, collections, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import requests

OUT = sys.argv[1]; DAYS = int(sys.argv[2]) if len(sys.argv) > 2 else 10
G, C, D = "https://gamma-api.polymarket.com", "https://clob.polymarket.com", "https://data-api.polymarket.com/v2"
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
NOW = dt.datetime.now(dt.timezone.utc); T1 = int(NOW.timestamp()); T0 = T1 - DAYS * 86400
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
def group(slug):
    for name, pat in (("kpi", "revenue|guidance|ant-q[0-9]"), ("valuation", "valuation|market-cap"), ("release", "released|debut|release-next")):
        if re.search(pat, slug): return name
    return "other"
def score(rows, mid, v, least): return sum(((v - abs(p - mid)) / v) ** 2 * n for p, n in rows if n >= least and abs(p - mid) < v - 1e-9)
def both(q1, q2, mid): return (2 * min(q1, q2) + max(q1, q2)) / 3 if 0.10 <= mid <= 0.90 else min(q1, q2)
def rate_of(m): return sum(float(c.get("rewardsDailyRate") or 0) for c in m.get("clobRewards") or [])

events = {}
for q in ("Anthropic", "Anthropic revenue", "Anthropic ANT", "Claude"):
    for status in ("active", "closed"):
        for page in range(1, 6):
            ev = (get(G + "/public-search", {"q": q, "limit_per_type": 50, "events_status": status, "page": page}) or {}).get("events") or []
            for e in ev:
                if re.search("anthropic|claude", e["slug"]) and not re.search("updown|-vs-|-or-|companies|labs|another", e["slug"]): events[e["slug"]] = e
            if not ev: break
rows = [dict(event=e["slug"], group=group(e["slug"]), slug=m["slug"], cid=m["conditionId"], yes=json.loads(m["clobTokenIds"])[0], rate=rate_of(m), min=float(m.get("rewardsMinSize") or 0),
             v=float(m.get("rewardsMaxSpread") or 0) / 100, vol=float(m.get("volume24hr") or 0), fee=float((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0.0,
             open=bool(m.get("acceptingOrders")) and bool(m.get("enableOrderBook")), end=m.get("endDate") or "")
        for e in events.values() if not e.get("closed") for m in e.get("markets") or [] if not m.get("closed") and m.get("clobTokenIds")]
say(f"Read {NOW:%Y-%m-%d %H:%M} UTC. Open Anthropic/Claude events: {len({r['event'] for r in rows})}, markets {len(rows)}, volume ${sum(r['vol'] for r in rows):,.0f} a day; "
    f"rewarded {sum(r['rate'] > 0 for r in rows)} markets, ${sum(r['rate'] for r in rows):,.0f} a day; no taker fee on {sum(not r['fee'] for r in rows)}; not accepting orders {sum(not r['open'] for r in rows)}.")

paid = [r for r in rows if r["rate"] > 0 and r["open"]]; books = {}
for i in range(0, len(paid), 300):
    for b in get(C + "/books", post=[{"token_id": r["yes"]} for r in paid[i:i + 300]]) or []: books[b["asset_id"]] = b
for r in paid:
    b = books.get(r["yes"]) or {}; v, least = r["v"], r["min"]
    bids = [(float(x["price"]), float(x["size"])) for x in b.get("bids") or []]; asks = [(float(x["price"]), float(x["size"])) for x in b.get("asks") or []]
    qb, qa = [p for p, n in bids if n >= least], [p for p, n in asks if n >= least]
    r["two_sided"] = bool(qb and qa and v > 0)
    if not r["two_sided"]: continue
    bb, ba = max(qb), min(qa); mid = (bb + ba) / 2
    r.update(bid=bb, ask=ba, mid=mid, spread=ba - bb, usd_bids=sum(p * n for p, n in bids if mid - p < v), usd_asks=sum((1 - p) * n for p, n in asks if p - mid < v))
    others = both(score(bids, mid, v, least), score(asks, mid, v, least), mid); r["others"] = others
    def pay(d, usd=None):
        lo, hi = max(mid - d, 0.001), min(mid + d, 0.999); n1, n2 = (usd / lo, usd / (1 - hi)) if usd else (least, least)
        ours = both(score([(lo, n1)], mid, v, least), score([(hi, n2)], mid, v, least), mid)
        return (r["rate"] * ours / (ours + others) if ours else 0.0), n1 * lo + n2 * (1 - hi)
    r["pay_1c"], r["pay_half"] = pay(min(0.01, v / 2), 50)[0], pay(v / 2, 50)[0]; r["pay_min"], r["cost_min"] = pay(v / 2)
ok = [r for r in paid if r["two_sided"]]; by_cid = {r["cid"]: r for r in ok}

def tape(cids, since):
    got, cursor = [], None
    while True:
        j = get(D + "/trades", {"condition": ",".join(cids), "limit": 500, "takerOnly": "true", "_": T1, **({"cursor": cursor} if cursor else {})}) or {}
        data = j.get("data") or []
        for x in data:      # in Yes terms: time, market, price, shares, whether the taker bought Yes
            yes = x["outcome_index"] == 0
            if x["timestamp"] >= since: got.append((x["timestamp"], x["condition_id"], x["price"] if yes else 1 - x["price"], x["size"], (x["side"] == "BUY") == yes))
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not data or data[-1]["timestamp"] < since or not cursor: return got
def mids(r):
    h = (get(D + "/prices-history", {"token_id": r["yes"], "start": T0, "end": T1, "bucket_seconds": 3600, "limit": 5000}) or {}).get("data") or []
    return r["cid"], sorted((x["timestamp"], x["price"]) for x in h)
with ThreadPoolExecutor(6) as ex:
    fills = [f for part in ex.map(lambda c: tape(c, T0), [list(by_cid)[i:i + 20] for i in range(0, len(by_cid), 20)]) for f in part]
    hist = dict(ex.map(mids, ok))
for r in ok: r.update(taker_usd=0.0, fills=0, mark_day=0.0, usd_day=0.0, mark_now=0.0, usd_now=0.0, n_day=0, n_lost=0, worst=0.0)
for t, cid, p, n, bought in fills:
    r = by_cid[cid]; usd = (p if bought else 1 - p) * n; r["taker_usd"] += usd; r["fills"] += 1; sign = -1 if bought else 1
    later = next((q for u, q in hist.get(cid) or [] if u >= t + 86400), None) if t + 86400 <= T1 else None
    if later is not None: r["mark_day"] += sign * (later - p) * n; r["usd_day"] += usd; r["n_day"] += 1; r["n_lost"] += sign * (later - p) < 0; r["worst"] = min(r["worst"], sign * (later - p) * n)
    elif t + 86400 > T1: r["mark_now"] += sign * (r["mid"] - p) * n; r["usd_now"] += usd

def line(name, g):
    if not g: return
    rest = sum(r["usd_bids"] + r["usd_asks"] for r in g); rate = sum(r["rate"] for r in g); u, ud = sum(r["taker_usd"] for r in g), sum(r["usd_day"] for r in g)
    say(f"  {name:<10} {len(g):>3} markets, pool ${rate:>5,.0f}/day, volume24hr ${sum(r['vol'] for r in g):>7,.0f}; resting in band ${sum(r['usd_bids'] for r in g):>8,.0f} bids + ${sum(r['usd_asks'] for r in g):>8,.0f} asks "
        f"= ${1000 * rate / max(rest, 1):.2f} a day per $1,000 resting; $50 a side in each: ${sum(r['pay_1c'] for r in g):.2f}/day at 1c, ${sum(r['pay_half'] for r in g):.2f}/day at half the band")
    say(f"  {'':<10} tape {DAYS}d: {sum(r['fills'] for r in g)} taker fills, ${u / DAYS:,.0f} a day (largest market {max(r['taker_usd'] for r in g) / max(u, 1):.0%}); makers' markout a day later "
        f"${sum(r['mark_day'] for r in g):+,.0f} on ${ud:,.0f} ({100 * sum(r['mark_day'] for r in g) / max(ud, 1):+.2f}%; makers behind on {sum(r['n_lost'] for r in g) / max(sum(r['n_day'] for r in g), 1):.0%} of fills; the worst single fill ${min(r['worst'] for r in g):+,.0f}); under a day old, at the midpoint now ${sum(r['mark_now'] for r in g):+,.0f} on ${sum(r['usd_now'] for r in g):,.0f}")
say(f"Rewarded, accepting orders: {len(paid)}; with a two-sided book of the minimum size: {len(ok)} (pool on the rest ${sum(r['rate'] for r in paid if not r['two_sided']):,.0f} a day). By group:")
for g in ("kpi", "valuation", "release", "other"): line(g, [r for r in ok if r["group"] == g])
line("ALL", ok)
say(); say(f"  {'market':<58} {'grp':<5} {'pool':>4} {'band':>5} {'min':>4} {'bid':>6} {'ask':>6} {'$bids':>7} {'$asks':>7} {'pay@1c':>6} {'@half':>6} {'vol24':>7} {'taker$/d':>8} {'mark1d':>7} {'%':>6}")
for r in sorted(ok, key=lambda r: -r["rate"])[:45]:
    say(f"  {r['slug'][:58]:<58} {r['group'][:5]:<5} {r['rate']:>4.0f} {100 * r['v']:>4.1f}c {r['min']:>4.0f} {r['bid']:>6.3f} {r['ask']:>6.3f} {r['usd_bids']:>7,.0f} {r['usd_asks']:>7,.0f} {r['pay_1c']:>6.2f} {r['pay_half']:>6.2f} "
        f"{r['vol']:>7,.0f} {r['taker_usd'] / DAYS:>8,.0f} {r['mark_day']:>+7,.0f} {100 * r['mark_day'] / max(r['usd_day'], 1):>+6.1f}")
best, left = [], 1000.0
for r in sorted(ok, key=lambda r: -r["pay_min"] / r["cost_min"]):
    if r["cost_min"] <= left: best.append(r); left -= r["cost_min"]
pay = sum(r["pay_min"] for r in best)
say(); say(f"$1,000 in minimum-size two-sided quotes at half the band in the {len(best)} markets that pay most per dollar, taken in that order until the money is used (${1000 - left:,.0f} tied up): formula pay ${pay:.2f} a day "
           f"(48.5% of it ${0.485 * pay:.2f}); largest market {max(r['pay_min'] for r in best) / max(pay, 1e-9):.0%} of it; those markets' takers ${sum(r['taker_usd'] for r in best) / DAYS:,.0f} a day, "
           f"makers' markout a day later {100 * sum(r['mark_day'] for r in best) / max(sum(r['usd_day'] for r in best), 1):+.2f}% of ${sum(r['usd_day'] for r in best):,.0f}")
say("    " + "; ".join(f"{r['slug'][-28:]} ${r['pay_min']:.2f}" for r in best))

# settled kpi events: every taker fill held to settlement (what the report itself did to resting orders)
done = [e for e in events.values() if e.get("closed") and group(e["slug"]) == "kpi"]
say(); say(f"Closed kpi events found by the search: {len(done)}" + (". Makers' result on every taker fill, held to settlement:" if done else " (no revenue report has settled yet, so the report day itself is not in any tape)."))
for e in sorted(done, key=lambda e: e.get("endDate") or ""):
    pays = {m["conditionId"]: json.loads(m["outcomePrices"])[0] == "1" for m in e.get("markets") or [] if m.get("outcomePrices") and m.get("closed")}
    if not pays: continue
    f = tape(list(pays), 0); usd = sum((p if b else 1 - p) * n for _, _, p, n, b in f); res = sum((-1 if b else 1) * (pays[c] - p) * n for _, c, p, n, b in f)
    last = [x for x in f if x[0] >= max((y[0] for y in f), default=0) - 3 * 86400]
    say(f"  {e['slug'][:56]:<56} ended {(e.get('endDate') or '')[:10]} {len(pays)} markets, {len(f):>5} fills ${usd:>9,.0f}: makers ${res:>+8,.0f} ({100 * res / max(usd, 1):+.1f}%); "
        f"last 3 days of trading ${sum((p if b else 1 - p) * n for _, _, p, n, b in last):,.0f}, makers ${sum((-1 if b else 1) * (pays[c] - p) * n for _, c, p, n, b in last):+,.0f}")
json.dump({"at": NOW.isoformat(), "days": DAYS, "rows": rows}, open(OUT + "/anthropic_pools.json", "w"))
open(OUT + "/anthropic_pools.txt", "w").write("\n".join(lines) + "\n")
