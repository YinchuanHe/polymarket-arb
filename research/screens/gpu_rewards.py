"""Screen (idea 52): what would quoting the monthly "average GPU rental price" bins pay from their maker reward pools?
Usage: gpu_rewards.py OUTDIR [DAYS=3]      (public reads only: Gamma, CLOB books and prices-history, Data API trades)
Writes gpu_rewards.json (one row a market, wallets never written) and prints the table and totals.

Formula (docs.polymarket.com/programs/liquidity-rewards): an order of at least rewardsMinSize shares at distance s from the
size-adjusted midpoint scores ((v - s) / v)^2 x shares, v = rewardsMaxSpread cents. Q1 = score of the bids, Q2 = of the asks
(the YES book already mirrors the NO book). A maker's score is max(min(Q1, Q2), max(Q1, Q2) / 3) with the midpoint in
[0.10, 0.90] and min(Q1, Q2) outside it; the day's pool is shared in proportion. The book does not say who owns which order,
so the others' total is bracketed: `one` = everything belongs to one maker, `hi` = the split that scores the most.
A two-sided quote of n shares (bid n at b, buy-NO n at 1 - a) ties up n x (1 - (a - b)) dollars."""
import sys, json, time, collections, statistics, datetime as dt, requests
OUT = sys.argv[1]; DAYS = float(sys.argv[2]) if len(sys.argv) > 2 else 3.0
SERIES = [g + "-average-rental-price" for g in ("h100", "h200", "b200", "b300")]
G, C, D = "https://gamma-api.polymarket.com", "https://clob.polymarket.com", "https://data-api.polymarket.com"
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
NOW = time.time(); TODAY = f"{dt.datetime.now(dt.timezone.utc):%Y-%m-%d}"; BANK = 1000.0

def get(url, post=None, **params):
    for a in range(5):
        try:
            r = s.post(url, json=post, timeout=60) if post is not None else s.get(url, params=params, timeout=60)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None

def rate(m):   # dollars a day of rewards that are running today
    return sum(float(c.get("rewardsDailyRate") or 0) for c in m.get("clobRewards") or [] if (c.get("startDate") or "0") <= TODAY <= (c.get("endDate") or "9"))

def side_score(levels, mid, v, n):   # levels [(price, shares)], only levels that could hold one qualifying order
    return sum(((v - abs(p - mid)) / v) ** 2 * q for p, q in levels if q >= n and abs(p - mid) < v - 1e-9)

def total(q1, q2, mid):   # one maker's score from its two sides
    return max(min(q1, q2), max(q1, q2) / 3) if 0.10 <= mid <= 0.90 else min(q1, q2)

def quote(row, n, s_):   # our score for n shares each side at distance s_ from the midpoint
    return total(*(2 * [((row["v"] - s_) / row["v"]) ** 2 * n if s_ < row["v"] and n >= row["min"] else 0.0]), row["mid"])

def pay(row, n, s_, who="hi"):
    mine = quote(row, n, s_); return row["rate"] * mine / (mine + row[who]) if mine > 0 else 0.0

# (a) the pool: markets that accept orders, are not closed, and whose reward is running today
events = [e for g in SERIES for e in get(G + "/events", series_slug=g, closed="false", limit=100) or []]
allm = [dict(m, event=e["slug"]) for e in events for m in e.get("markets") or []]
placeholder = sum(rate(m) for m in allm if not (m.get("acceptingOrders") and not m.get("closed")))
ms = [m for m in allm if m.get("acceptingOrders") and not m.get("closed") and rate(m) > 0]
print(f"{len(events)} open events, {len(allm)} markets; live rewarded {len(ms)}, pool ${sum(map(rate, ms)):,.0f} a day "
      f"(+${placeholder:,.0f} a day listed on markets that take no orders)")

# (b) who is there: the YES book of every market
tok = {json.loads(m["clobTokenIds"])[0]: m for m in ms}; books = {}
for i in range(0, len(tok), 50):
    for b in get(C + "/books", post=[{"token_id": t} for t in list(tok)[i:i + 50]]) or []: books[b["asset_id"]] = b
rows = []
for t, m in tok.items():
    b = books.get(t) or {}; n = float(m.get("rewardsMinSize") or 0); v = float(m.get("rewardsMaxSpread") or 0) / 100
    bids = sorted(((float(x["price"]), float(x["size"])) for x in b.get("bids") or []), reverse=True)
    asks = sorted((float(x["price"]), float(x["size"])) for x in b.get("asks") or [])
    qb, qa = [x for x in bids if x[1] >= n], [x for x in asks if x[1] >= n]
    if not qb or not qa or v <= 0: continue
    bb, ba = qb[0][0], qa[0][0]; mid = (bb + ba) / 2; tick = float(m.get("orderPriceMinTickSize") or 0.01)
    q1, q2 = side_score(bids, mid, v, n), side_score(asks, mid, v, n)
    row = {"slug": m["slug"], "event": m["event"], "cid": m["conditionId"], "token": t, "rate": rate(m), "min": n, "v": v, "mid": mid, "tick": tick,
           "spread": ba - bb, "vol24": float(m.get("volume24hr") or 0), "q1": q1, "q2": q2,
           "usd_bid": sum(p * q for p, q in bids if abs(p - mid) < v), "usd_ask": sum((1 - p) * q for p, q in asks if abs(p - mid) < v),
           "touch_shares": qb[0][1] + qa[0][1],
           "one": total(q1, q2, mid), "hi": (q1 + q2 + min(q1, q2)) / 3 if 0.10 <= mid <= 0.90 else min(q1, q2)}
    best = (ba - bb) / 2; edge = v - tick; cost = lambda d: 1 - 2 * d     # dollars tied up per share quoted on both sides
    row.update(best_s=best, pay_best=pay(row, BANK / cost(best), best), pay_best_one=pay(row, BANK / cost(best), best, "one"),
               pay_half=pay(row, BANK / cost(v / 2), v / 2), pay_edge=pay(row, BANK / cost(edge), edge),
               pay_min=pay(row, n, best), cost_min=n * cost(best))
    rows.append(row)

# (c) $1,000 split across the markets: add one minimum-size quote at a time where it adds the most pay per dollar
def split(s_of):
    held = collections.Counter(); left = BANK
    while True:
        opts = [((pay(r, held[r["slug"]] + r["min"], s_of(r)) - pay(r, held[r["slug"]], s_of(r))) / (r["min"] * (1 - 2 * s_of(r))), r) for r in rows
                if r["min"] * (1 - 2 * s_of(r)) <= left]
        if not opts or max(o[0] for o in opts) <= 0: break
        _, r = max(opts, key=lambda o: o[0]); held[r["slug"]] += r["min"]; left -= r["min"] * (1 - 2 * s_of(r))
    return held, sum(pay(r, held[r["slug"]], s_of(r)) for r in rows), sum(pay(r, held[r["slug"]], s_of(r), "one") for r in rows)
plans = {"best": split(lambda r: r["best_s"]), "half": split(lambda r: r["v"] / 2), "edge": split(lambda r: r["v"] - r["tick"])}

# (d, e) the tape of the last DAYS days: taker dollars a day, wallets (counted, never kept), and what the makers' fills lost.
# takerOnly=false gives the taker's row and one row for each maker it met; the maker rows are the ones takerOnly=true does not give.
by_cid = {r["cid"]: r for r in rows}; since = NOW - DAYS * 86400; fills = []; seen = set(); takers = set(); maker_usd = collections.Counter()
for taker_only in ("true", "false"):
    for i in range(0, len(rows), 20):
        cursor = None
        while True:
            j = get(D + "/v2/trades", condition=",".join(r["cid"] for r in rows[i:i + 20]), limit=500, takerOnly=taker_only, _=int(NOW), **({"cursor": cursor} if cursor else {}))
            data = (j or {}).get("data") or []
            for x in data:
                key = (x["transaction_hash"], x["proxy_wallet"], x["token_id"], x["side"], x["size"])
                if x["timestamp"] < since or x["condition_id"] not in by_cid: continue
                if taker_only == "true":
                    yes = x["outcome_index"] == 0; takers.add(x["proxy_wallet"]); seen.add(key)   # price and direction in YES terms
                    fills.append((x["condition_id"], x["timestamp"], x["price"] if yes else 1 - x["price"], x["size"], (x["side"] == "BUY") == yes, x["price"] * x["size"], x["transaction_hash"]))
                elif key not in seen: maker_usd[x["proxy_wallet"]] += x["price"] * x["size"]
            cursor = ((j or {}).get("pagination") or {}).get("next_cursor")
            if not data or data[-1]["timestamp"] < since or not cursor: break
top = sorted(maker_usd.values(), reverse=True); share = lambda k: sum(top[:k]) / max(sum(top), 1)

hist = {}
for r in rows:
    h = (get(C + "/prices-history", market=r["token"], interval="max", fidelity=60) or {}).get("history") or []
    hist[r["cid"]] = [(x["t"], x["p"]) for x in h]
def later(cid, t):   # first hourly midpoint at or after t
    return next((p for u, p in hist[cid] if u >= t), None)
for r in rows:
    h = hist[r["cid"]]; day = [abs(later(r["cid"], u + 86400) - p) for u, p in h[-24 * 14::6] if later(r["cid"], u + 86400) is not None]
    r["day_move"] = statistics.mean(day) if day else None; mine = [f for f in fills if f[0] == r["cid"]]
    r["taker_usd_day"] = sum(f[5] for f in mine) / DAYS; r["taker_shares_day"] = sum(f[3] for f in mine) / DAYS
    for name, lag in (("m1h", 3600), ("m24h", 86400)):      # the makers' result per share filled: + if the price stayed, - if it ran through them
        got = [(q, (p - z) * (1 if buy else -1)) for _, t, p, q, buy, _, _ in mine for z in [later(r["cid"], t + lag)] if z is not None]
        r[name] = sum(q * e for q, e in got) / sum(q for q, _ in got) if got else None; r[name + "_shares"] = sum(q for q, _ in got)

def wavg(key):
    xs = [(r[key + "_shares"], r[key]) for r in rows if r.get(key) is not None]; return sum(a * b for a, b in xs) / sum(a for a, _ in xs) if xs else None
pool = sum(r["rate"] for r in rows); usd_day = sum(r["taker_usd_day"] for r in rows); m1, m24 = wavg("m1h"), wavg("m24h")
print(f"\n{'market':58} {'$/day':>6} {'min':>4} {'mid':>6} {'sprd':>5} {'$bid in':>8} {'$ask in':>8} {'Q one':>8} {'Q hi':>8} {'$1k best':>8} {'half':>6} {'edge':>6} {'taker$/d':>9} {'|d|24h':>6} {'mk24h':>7}")
for r in sorted(rows, key=lambda r: -r["pay_best"]):
    f = lambda x, w, d: f"{x:>{w}.{d}f}" if x is not None else " " * (w - 1) + "-"
    print(f"{r['slug'].replace('-average-rental-price-in', '')[:58]:58} {r['rate']:6.1f} {r['min']:4.0f} {r['mid']:6.3f} {r['spread']:5.3f} {r['usd_bid']:8,.0f} {r['usd_ask']:8,.0f} {r['one']:8,.0f} {r['hi']:8,.0f} "
          f"{r['pay_best']:8.2f} {r['pay_half']:6.2f} {r['pay_edge']:6.3f} {r['taker_usd_day']:9,.0f} {f(r['day_move'], 6, 3)} {f(r['m24h'], 7, 4)}")
print(f"\npool on books read: ${pool:,.0f} a day over {len(rows)} markets; resting inside the bands ${sum(r['usd_bid'] for r in rows):,.0f} bid + ${sum(r['usd_ask'] for r in rows):,.0f} ask"
      f" = ${pool / (sum(r['usd_bid'] + r['usd_ask'] for r in rows) / 1000):.2f} a day per $1,000 already resting")
for name, (held, hi, one) in plans.items():
    print(f"$1,000 split, quotes at the {name:4}: {len(held)} markets, {sum(held.values()):,.0f} shares a side, paid ${hi:.2f} a day (others at most) to ${one:.2f} (others one maker)")
# an allowance for our fills: the day's taker shares shared with the touch in proportion to size, each losing what the makers' fills lost over 24h
held = plans["best"][0]; fill_sh = fill_pnl = 0.0
for r in rows:
    n = held[r["slug"]]; got = r["taker_shares_day"] * 2 * n / (2 * n + r["touch_shares"]); fill_sh += got; fill_pnl += got * (r["m24h"] if r["m24h"] is not None else m24 or 0)
print(f"tape, last {DAYS:g} days: {len(fills)} taker fills in {len({f[6] for f in fills})} transactions, ${usd_day:,.0f} a day; {len(takers)} taker wallets, {len(maker_usd)} maker wallets, {len(set(maker_usd) - takers)} of them never a taker"
      f"; the top 1 / 3 / 10 makers have {share(1):.0%} / {share(3):.0%} / {share(10):.0%} of the maker dollars")
print(f"makers' result per share filled (taker price against the hourly midpoint later; + is good for the maker): 1h {m1 if m1 is None else round(m1, 4)}, 24h {m24 if m24 is None else round(m24, 4)}"
      f"; mean |24h move| of the midpoint, median market {statistics.median(r['day_move'] for r in rows if r['day_move'] is not None):.3f}")
print(f"best split: our share of the touch would be filled about {fill_sh:,.0f} shares a day; at each market's makers' 24h result that is ${fill_pnl:+.2f} a day")
json.dump({"at": dt.datetime.now(dt.timezone.utc).isoformat(), "days": DAYS, "pool": pool, "placeholder_pool": placeholder, "rows": rows,
           "plans": {k: {"held": dict(h), "pay_hi": a, "pay_one": b} for k, (h, a, b) in plans.items()},
           "tape": {"fills": len(fills), "usd_day": usd_day, "taker_wallets": len(takers), "maker_wallets": len(maker_usd), "maker_never_taker": len(set(maker_usd) - takers),
                    "maker_top_share": [share(k) for k in (1, 3, 10)], "maker_1h": m1, "maker_24h": m24, "our_fill_shares_day": fill_sh, "our_fill_pnl_day": fill_pnl}}, open(OUT + "/gpu_rewards.json", "w"))
