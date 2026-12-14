"""Screen (idea 12): is a reward pool thinner on a market's first days than a week or three later?
Usage: reward_first_days.py OUTDIR      (public reads only; writes reward_first_days.json and prints the comparison)

Reads: the CLOB list of rewarded markets (clob.polymarket.com/rewards/markets/multi: creation time, reward rate, band, minimum
size) because Gamma lists about 10,000 new markets a day and cannot be paged back 21 days; Gamma /markets?condition_ids= to
keep only markets that accept orders and are not closed; one book a market, all read within a minute.
A CROSS-SECTION: markets 0-3 days old now against other markets 7-21 days old now, not the same markets followed over time.
Score and pay as in gpu_rewards.py (docs.polymarket.com/programs/liquidity-rewards): ((v - s) / v)^2 x shares for orders of
the minimum size within v of the midpoint; the others are credited with the most the book could be scoring; our quote is
$1,000 on both sides at the best bid and ask."""
import sys, json, time, statistics, datetime as dt, requests
OUT = sys.argv[1]; G, C = "https://gamma-api.polymarket.com", "https://clob.polymarket.com"
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
NOW = dt.datetime.now(dt.timezone.utc); TODAY = f"{NOW:%Y-%m-%d}"; BANK = 1000.0

def get(url, post=None, params=None):
    for a in range(5):
        try:
            r = s.post(url, json=post, timeout=60) if post is not None else s.get(url, params=params, timeout=60)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None
def when(x): return dt.datetime.fromisoformat(x.replace("Z", "+00:00").replace(" ", "T").replace("+00", "+00:00").replace("+00:00:00", "+00:00"))
def days(x): return (NOW - when(x)).total_seconds() / 86400
def total(q1, q2, mid): return max(min(q1, q2), max(q1, q2) / 3) if 0.10 <= mid <= 0.90 else min(q1, q2)

listed, cursor = [], None
while True:
    j = get(C + "/rewards/markets/multi", params={"page_size": 500, **({"next_cursor": cursor} if cursor else {})}) or {}
    listed += j.get("data") or []; cursor = j.get("next_cursor")
    if not j.get("data") or cursor in (None, "LTE="): break
cand = {}
for x in listed:
    rate = sum(float(c.get("rate_per_day") or 0) for c in x.get("rewards_config") or [] if (c.get("start_date") or "0") <= TODAY <= (c.get("end_date") or "9"))
    age = days(x["created_at"]) if x.get("created_at") else None
    if rate > 0 and age is not None and (age <= 3 or 7 <= age <= 21) and len(x.get("tokens") or []) == 2:
        start = min(c["start_date"] for c in x["rewards_config"] if c.get("start_date"))
        cand[x["condition_id"]] = {"slug": x["market_slug"], "cid": x["condition_id"], "age": age, "group": "new 0-3d" if age <= 3 else "old 7-21d", "rate": rate,
                                   "min": float(x["rewards_min_size"]), "v": float(x["rewards_max_spread"]) / 100, "token": x["tokens"][0]["token_id"],
                                   "left": -days(x["end_date"]) if x.get("end_date") else None, "reward_age": (NOW - when(start + "T00:00:00Z")).total_seconds() / 86400}
print(f"{len(listed)} markets on the reward list; with a reward running today and 0-3 or 7-21 days old: {len(cand)}", flush=True)

live, ids = [], list(cand)     # the placeholder check: Gamma must say the market accepts orders and is not closed
for i in range(0, len(ids), 50):
    for m in get(G + "/markets", params=[("condition_ids", c) for c in ids[i:i + 50]] + [("limit", 100)]) or []:
        if m.get("acceptingOrders") and not m.get("closed") and m["conditionId"] in cand:
            live.append(dict(cand[m["conditionId"]], vol24=float(m.get("volume24hr") or 0), fee=bool(m.get("feesEnabled")) and float((m.get("feeSchedule") or {}).get("rate") or 0) > 0))
print(f"accept orders and not closed: {len(live)} (dropped {len(cand) - len(live)})", flush=True)

READ = [f"{dt.datetime.now(dt.timezone.utc):%H:%M:%S}Z"]; books = {}
for i in range(0, len(live), 300):
    for b in get(C + "/books", post=[{"token_id": r["token"]} for r in live[i:i + 300]]) or []: books[b["asset_id"]] = b
READ.append(f"{dt.datetime.now(dt.timezone.utc):%H:%M:%S}Z"); rows = []; stamps = sorted(int(b.get("timestamp") or 0) / 1000 for b in books.values())
for r in live:
    b = books.get(r["token"]) or {}; n, v = r["min"], r["v"]
    bids = sorted(((float(x["price"]), float(x["size"])) for x in b.get("bids") or []), reverse=True)
    asks = sorted((float(x["price"]), float(x["size"])) for x in b.get("asks") or [])
    qb, qa = [x for x in bids if x[1] >= n], [x for x in asks if x[1] >= n]
    if not qb or not qa or v <= 0 or qa[0][0] - qb[0][0] >= 2 * v:      # no two-sided qualifying book: nobody is scoring and there is no midpoint to quote around
        r.update(empty=True, usd_in=0.0, pay=None); rows.append(r); continue
    mid = (qb[0][0] + qa[0][0]) / 2; d = (qa[0][0] - qb[0][0]) / 2; sc = lambda lv: sum(((v - abs(p - mid)) / v) ** 2 * q for p, q in lv if q >= n and abs(p - mid) < v - 1e-9)
    q1, q2 = sc(bids), sc(asks); hi = (q1 + q2 + min(q1, q2)) / 3 if 0.10 <= mid <= 0.90 else min(q1, q2)
    mine = ((v - d) / v) ** 2 * BANK / (1 - 2 * d)
    r.update(empty=False, mid=mid, spread=2 * d, usd_in=sum(p * q for p, q in bids if abs(p - mid) < v) + sum((1 - p) * q for p, q in asks if abs(p - mid) < v),
             others_hi=hi, others_one=total(q1, q2, mid), pay=r["rate"] * mine / (mine + hi), pay_one=r["rate"] * mine / (mine + total(q1, q2, mid)))
    rows.append(r)
utc = lambda x: f"{dt.datetime.fromtimestamp(x, dt.timezone.utc):%H:%M:%S}Z"
print(f"books read {READ[0]} to {READ[1]} on {TODAY}; the books' own timestamps run {utc(stamps[0])} to {utc(stamps[-1])}, median {utc(stamps[len(stamps) // 2])}\n")

def q(xs, p): xs = sorted(xs); return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else float("nan")
def line(name, g):
    ok = [r for r in g if not r["empty"]]
    if not g: return
    print(f"{name:34} {len(g):5} markets  pool ${sum(r['rate'] for r in g):8,.0f}/day  no two-sided book {len(g) - len(ok):4}  $ inside band: median {q([r['usd_in'] for r in ok], .5):9,.0f} (quartiles {q([r['usd_in'] for r in ok], .25):,.0f} - {q([r['usd_in'] for r in ok], .75):,.0f})"
          f"  pay per $1,000 a day: median {q([r['pay'] for r in ok], .5):6.2f} (quartiles {q([r['pay'] for r in ok], .25):.2f} - {q([r['pay'] for r in ok], .75):.2f}), others one maker {q([r['pay_one'] for r in ok], .5):.2f}"
          f"  pool / $1,000 resting {sum(r['rate'] for r in ok) / max(sum(r['usd_in'] for r in ok), 1) * 1000:6.2f}")
GROUPS = ("new 0-3d", "old 7-21d"); BUCKETS = ((0, 5), (5, 20), (20, 100), (100, 1e9))
for g in GROUPS: line(g, [r for r in rows if r["group"] == g])
line("  of new: first day (0-1d)", [r for r in rows if r["age"] <= 1]); line("  of new: 1-3d", [r for r in rows if 1 < r["age"] <= 3])
print("\nby reward size ($ a day):")
for lo, hi in BUCKETS:
    for g in GROUPS: line(f"  ${lo:g}-{hi:g}  {g}", [r for r in rows if r["group"] == g and lo <= r["rate"] < hi])
print("\nonly markets with more than 21 days left to run (takes out games and dailies, which are all young):")
for g in GROUPS: line("  " + g, [r for r in rows if r["group"] == g and (r["left"] or 0) > 21])
for lo, hi in BUCKETS:
    for g in GROUPS: line(f"  ${lo:g}-{hi:g}  {g}", [r for r in rows if r["group"] == g and lo <= r["rate"] < hi and (r["left"] or 0) > 21])
print("\nonly old markets whose reward itself started in the last 3 days (an old market, a new pool):")
line("  old 7-21d, reward 0-3d old", [r for r in rows if r["group"] == "old 7-21d" and r["reward_age"] <= 3]); line("  old 7-21d, reward older", [r for r in rows if r["group"] == "old 7-21d" and r["reward_age"] > 3])
new = [r for r in rows if r["group"] == "new 0-3d"]
print(f"\nnew rewarded markets still live: {sum(r['age'] <= 1 for r in new)} created in the last day (pool ${sum(r['rate'] for r in new if r['age'] <= 1):,.0f}), {len(new) / 3:.0f} a day over three days (pool ${sum(r['rate'] for r in new) / 3:,.0f} a day of new pools); "
      f"pool size median ${q([r['rate'] for r in new], .5):g}, 90th percentile ${q([r['rate'] for r in new], .9):g}, largest ${max(r['rate'] for r in new):g}; "
      f"with more than 21 days left: {sum((r['left'] or 0) > 21 for r in new)}; with a taker fee: {sum(r['fee'] for r in new)}")

def split(g):    # $1,000 over a group: one minimum-size quote at a time where it adds the most pay per dollar
    held = {}; left = BANK; pay = lambda r, n: r["rate"] * (w := ((r["v"] - r["spread"] / 2) / r["v"]) ** 2 * n) / (w + r["others_hi"]) if n else 0.0
    while True:
        opts = [((pay(r, held.get(r["cid"], 0) + r["min"]) - pay(r, held.get(r["cid"], 0))) / r["min"], r) for r in g if not r["empty"] and r["min"] * (1 - r["spread"]) <= left]
        if not opts: break
        _, r = max(opts, key=lambda o: o[0]); held[r["cid"]] = held.get(r["cid"], 0) + r["min"]; left -= r["min"] * (1 - r["spread"])
    by = {r["cid"]: r for r in g}; return len(held), sum(pay(by[c], n) for c, n in held.items()), sum(by[c]["vol24"] for c in held)
print("\n$1,000 split in minimum-size quotes at the best prices, wherever the formula pays most per dollar:")
for name, g in (("new 0-3d", new), ("old 7-21d", [r for r in rows if r["group"] == "old 7-21d"]), ("new 0-3d, more than 21 days left", [r for r in new if (r["left"] or 0) > 21]),
                ("old 7-21d, more than 21 days left", [r for r in rows if r["group"] == "old 7-21d" and (r["left"] or 0) > 21])):
    k, paid, vol = split(g); empty = [r for r in g if r["empty"]]
    print(f"  {name:34} {k:3} markets, paid ${paid:7.2f} a day by the formula; those markets traded ${vol:,.0f} in 24h.  Pools on markets with no two-sided qualifying book: ${sum(r['rate'] for r in empty):,.0f} a day over {len(empty)} markets")
json.dump({"at": NOW.isoformat(), "books_read": READ, "book_stamps": [utc(stamps[0]), utc(stamps[-1])], "rows": rows}, open(OUT + "/reward_first_days.json", "w"))
