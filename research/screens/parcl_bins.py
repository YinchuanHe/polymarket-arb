"""Screen (idea 60): "median home value in <city> on <date>" bins against the daily Parcl Labs sales price index.
Reads public Gamma /public-search and /events, the index series the public Parcl resolution page itself reads
(www.parcllabs.com/api/prediction-markets/price-feed-v2, no key), CLOB /books and the Data API /v2/trades (taker fills).
Read requests only; wallets are counted through a short hash, never written.

  parcl_bins.py OUTDIR      -> events.json, feed.json, tape/, report.txt

The rules (read from each event): value = index (dollars a square foot) of the named Parcl_ID on the date * the square
feet the rules state; a value exactly on an edge goes to the higher bin. The index is read as it stands today.
"Stays" for an open event = share of all past windows of the same length (days left) in that city's series, from 2025-01-01,
whose change would leave today's value inside today's bin. The feed read here is the "v2" series; the Parcl page reads
settled markets of an older feed version from a service that needs a login, so settled events may not match it. Taker fee a share = rate * p * (1 - p), rate from the market."""
import sys, os, re, json, time, hashlib, statistics, collections, datetime as dt, requests
OUT = sys.argv[1]; os.makedirs(f"{OUT}/tape", exist_ok=True)
G, DATA, CLOB, FEED = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com/v2", "https://clob.polymarket.com", "https://www.parcllabs.com/api/prediction-markets/price-feed-v2"
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"; P = []; pr = lambda *a: (P.append(" ".join(str(x) for x in a)), print(*a, flush=True))

def get(url, params=None):
    for a in range(5):
        try:
            r = s.get(url, params=params, timeout=60)
            if r.status_code == 200: return r.json()
            if r.status_code in (400, 401, 403, 404, 410): return None
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None
def edges(title):                                                      # "<$503K", "$503K - $507K", "$521K+", "321 - 324k", ">339k" -> [lo, hi) in dollars
    found = re.findall(r"(\d[\d.,]*)\s*([KkMm])?", title); unit = [u for _, u in found if u][-1]                 # a number without a unit takes the title's
    n = [float(a.replace(",", "")) * (1e6 if (u or unit) in "Mm" else 1e3) for a, u in found]
    return (0, n[0]) if "<" in title else (n[0], 1e12) if "+" in title or ">" in title else (n[0], n[1])

# 1. the events
slugs = set()
for page in range(1, 8):
    j = get(G + "/public-search", {"q": "median home value", "limit_per_type": 50, "page": page}) or {}
    new = {e["slug"] for e in j.get("events", []) if "median-home-value" in e["slug"]} - slugs
    if not new: break
    slugs |= new
evs = []; skipped = 0
for slug in sorted(slugs):
    e = (get(G + "/events", {"slug": slug}) or [None])[0]; d = (e or {}).get("description") or ""
    pid, sq, day = re.search(r"Parcl_ID: (\d+)", d), re.search(r"by ([\d,]+) square feet", d), re.search(r"on (\w+ \d+, \d{4})", d)
    try: bins = [dict(title=m["groupItemTitle"], edges=edges(m["groupItemTitle"]), cond=m["conditionId"], tokens=json.loads(m["clobTokenIds"]), won=json.loads(m["outcomePrices"])[0] in ("1", "1.0"),
                      rate=(m.get("feeSchedule") or {}).get("rate", 0) if m.get("feesEnabled") else 0, vol24=float(m.get("volume24hr") or 0)) for m in e["markets"]]
    except Exception: bins = None
    if not (pid and sq and day and bins): skipped += 1; continue
    evs.append(dict(slug=slug, closed=e["closed"], pid=pid.group(1), sqft=float(sq.group(1).replace(",", "")), date=dt.datetime.strptime(day.group(1), "%B %d, %Y").strftime("%Y-%m-%d"),
                    volume=float(e.get("volume") or 0), bins=sorted(bins, key=lambda b: b["edges"])))
json.dump(evs, open(f"{OUT}/events.json", "w"))
pr(f"events found {len(slugs)}, read {len(evs)} (rules not in the Parcl_ID / square feet / date form: {skipped}); settled {sum(e['closed'] for e in evs)}, open {sum(not e['closed'] for e in evs)}")

# 2. the index
today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"); feed = {}
for pid in sorted({e["pid"] for e in evs}):
    j = get(FEED, {"parclId": pid, "startDate": "2025-01-01", "endDate": today})
    feed[pid] = {x["date"]: x["value"] for x in (j or {}).get("series", {}).get(pid, {}).get("data", [])}
json.dump(feed, open(f"{OUT}/feed.json", "w"))
pr("index series:", {p: (len(v), max(v) if v else None) for p, v in feed.items()})
def stats(v):
    d = sorted(v); x = [v[k] for k in d]; ch = [b / a - 1 for a, b in zip(x, x[1:])]; m = statistics.mean(ch)
    ac = sum((a - m) * (b - m) for a, b in zip(ch, ch[1:])) / sum((a - m) ** 2 for a in ch)
    span = lambda n: sorted(abs(x[i + n] / x[i] - 1) for i in range(len(x) - n))
    return x, ch, ac, span
for pid, v in feed.items():
    if len(v) < 100: continue
    x, ch, ac, span = stats(v); q = lambda n, p: 100 * span(n)[int(p * (len(x) - n - 1))]
    pr(f"  Parcl {pid}: days {len(x)}, median daily move {100 * statistics.median(abs(c) for c in ch):.3f}%, day-to-day correlation of moves {ac:.2f},"
       f" 10-day move median {q(10, .5):.2f}% 95th {q(10, .95):.2f}% max {q(10, 1):.2f}% | 30-day median {q(30, .5):.2f}% 95th {q(30, .95):.2f}% max {q(30, 1):.2f}%")

# 3. open events: today's bin, the past windows that would leave it, and the book
pr(f"\nOPEN EVENTS, read {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M}Z")
tot_usd = tot_gain = 0
for ev in [e for e in evs if not e["closed"]]:
    v = feed.get(ev["pid"]) or {}
    if not v: pr("  no index for", ev["slug"]); continue
    last = max(v); val = v[last] * ev["sqft"]; left = (dt.date.fromisoformat(ev["date"]) - dt.date.fromisoformat(last)).days
    b = next(b for b in ev["bins"] if b["edges"][0] <= val < b["edges"][1]); x = [v[k] for k in sorted(v)]; lo, hi = b["edges"]
    moves = [x[i + left] / x[i] for i in range(len(x) - left)] if left > 0 else [1.0]; stay = sum(lo <= val * m < hi for m in moves) / len(moves)
    trend = val * (x[-1] / x[-8]) ** (left / 7); gap = min(abs(val / e_ - 1) for e_ in (lo, hi) if 0 < e_ < 1e12)
    bk = {y["asset_id"]: y for y in s.post(CLOB + "/books", json=[{"token_id": t} for t in b["tokens"]], timeout=60).json()}
    asks = sorted((float(o["price"]), float(o["size"])) for o in bk.get(b["tokens"][0], {}).get("asks", [])); bids = sorted(((float(o["price"]), float(o["size"])) for o in bk.get(b["tokens"][0], {}).get("bids", [])), reverse=True)
    fee = lambda p: b["rate"] * p * (1 - p); good = [(p, q) for p, q in asks if p + fee(p) < 0.995]
    usd = sum(p * q for p, q in good); gain = sum(q * (1 - p - fee(p)) for p, q in good); tot_usd += usd; tot_gain += gain
    need, cost, got = 1000.0, 0.0, 0.0                                   # what the first $1,000 at the asks buys
    for p_, q in asks:
        take = min(q, need / (p_ + fee(p_))); cost += take * (p_ + fee(p_)); got += take; need -= take * (p_ + fee(p_))
        if need < 0.01: break
    first = f"first ${cost:,.0f} at the asks: average {cost / got:.4f} with fee, gain if it holds ${got - cost:,.2f}" if got else "no asks"
    pr(f"  {ev['slug'][41:75]:34} {first} | index day {last}, value ${val:,.0f}, bin {b['title']}, nearest edge {100 * gap:.2f}% away, days left {left}, last 7 days {100 * (x[-1] / x[-8] - 1):+.2f}%"
       f" (carried on: ${trend:,.0f}{'' if lo <= trend < hi else ' = OUT of the bin'}) | past windows that stay {100 * stay:.1f}% of {len(moves)}"
       f" | YES bid {bids[0][0] if bids else '-'} ask {asks[0][0] if asks else '-'} x {asks[0][1] if asks else 0:.0f}, fee {fee(asks[0][0]) if asks else 0:.4f}"
       f" | asks under 0.995 after fee: ${usd:,.0f}, gain if it holds ${gain:,.2f} | 24h volume ${sum(y['vol24'] for y in ev['bins']):,.0f}")
pr(f"  TOTAL at the asks of today's bins: ${tot_usd:,.0f} of stake, ${tot_gain:,.2f} gain if every bin holds")

# 4. settled events: the bin holding the index N days before the date, whether it won, what takers paid for it then
def tape(ev):
    f = f"{OUT}/tape/{ev['slug']}.json"
    if os.path.exists(f): return json.load(open(f))
    conds, rows, cursor = [b["cond"] for b in ev["bins"]], [], None
    for _ in range(60):
        j = get(DATA + "/trades", {"condition": ",".join(conds), "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})}) or {}
        d = j.get("data") or []; cursor = (j.get("pagination") or {}).get("next_cursor")
        rows += [[x["timestamp"], conds.index(x["condition_id"]), x["side"], x["outcome_index"], x["price"], x["size"], hashlib.sha1(x["proxy_wallet"].encode()).hexdigest()[:10]] for x in d]
        if not d or not cursor or not (j.get("pagination") or {}).get("has_more"): break
    json.dump(rows, open(f, "w")); return rows
res = collections.defaultdict(list); read = agree = 0; usd_all = 0; nfill = 0; wallets = set()
for ev in [e for e in evs if e["closed"]]:
    v = feed.get(ev["pid"]) or {}; rows = tape(ev); usd_all += sum(r[4] * r[5] for r in rows); nfill += len(rows); wallets |= {r[6] for r in rows}
    if ev["date"] not in v: continue
    final = v[ev["date"]] * ev["sqft"]; won = [b["title"] for b in ev["bins"] if b["won"]]; mine = [b["title"] for b in ev["bins"] if b["edges"][0] <= final < b["edges"][1]]
    read += 1; agree += won == mine
    if won != mine: pr(f"  settled differently from today's index: {ev['slug'][:80]} index value ${final:,.0f} -> {mine}, settled {won}")
    T = dt.datetime.fromisoformat(ev["date"]).replace(tzinfo=dt.timezone.utc).timestamp()
    for n in (45, 30, 14, 7, 3, 1):
        day = (dt.date.fromisoformat(ev["date"]) - dt.timedelta(days=n)).isoformat()
        if day not in v: continue
        i = next(k for k, b in enumerate(ev["bins"]) if b["edges"][0] <= v[day] * ev["sqft"] < b["edges"][1]); b = ev["bins"][i]
        f = [r for r in rows if r[1] == i and T - n * 86400 <= r[0] < T - (n - 2) * 86400]                    # two days of fills from the index day on
        buys = [(r[4] if r[3] == 0 else 1 - r[4], r[5]) for r in f if (r[2] == "BUY") == (r[3] == 0)]
        cost = sum(p * q for p, q in buys) / sum(q for _, q in buys) if buys else None
        res[n].append(dict(won=b["won"], cost=cost, usd=sum(p * q for p, q in buys), rate=b["rate"], ev=ev["slug"]))
dates = sorted({e["date"] for e in evs if e["closed"]})
pr(f"\nSETTLED EVENTS {sum(e['closed'] for e in evs)} on {len(dates)} dates {dates[0] if dates else ''}..{dates[-1] if dates else ''} | taker fills {nfill} ${usd_all:,.0f} | wallets {len(wallets)}"
   f" | settled bin = bin of today's index in {agree} of {read} with an index value for the date")
for n, r in sorted(res.items(), reverse=True):
    c = [x for x in r if x["cost"] is not None]; out = [x["won"] - x["cost"] - x["rate"] * x["cost"] * (1 - x["cost"]) for x in c]
    pr(f"  {n:>2} days before: events {len(r)}, the bin holding the index won {100 * sum(x['won'] for x in r) / len(r):.0f}% | with taker buys of it in the next 2 days: {len(c)},"
       f" paid {statistics.mean(x['cost'] for x in c) if c else 0:.3f}, won {statistics.mean(x['won'] for x in c) if c else 0:.3f}, result a share {statistics.mean(out) if out else 0:+.3f}"
       f" (standard error {statistics.stdev(out) / len(out) ** .5 if len(out) > 1 else 0:.3f}), those buys ${sum(x['usd'] for x in c):,.0f}, largest event {100 * max([x['usd'] for x in c], default=0) / max(1e-9, sum(x['usd'] for x in c)):.0f}%")
open(f"{OUT}/report.txt", "w").write("\n".join(P) + "\n")
