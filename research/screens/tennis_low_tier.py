"""Screen (idea 67): quoting the UTR Pro Tennis Tour match markets (series utr-games, listed since late November 2026).
Does a maker who quotes before the match earn the wide spread, or is the maker picked off?
Usage: tennis_low_tier.py OUTDIR [SERIES=utr-games]

Reads (read requests only): Gamma /events for the series (one moneyline market a match, with gameStartTime), the taker fills of
every settled match from the Data API (/v2/trades, takerOnly), cached in OUTDIR/tape_<series>.json as
[time, match index, outcome index, price, shares, taker bought, taker number], and the live books of matches not yet started
(CLOB POST /books). A taker number is a count in order of first appearance; no wallet address is written anywhere.

The maker took the other side of each taker fill at the same price, so the makers' result at settlement is minus the takers'
result before the fee (the taker pays the fee; the makers' share of it, the rebate, is not counted). Fills are split by the
market's scheduled start: more than an hour before, the last hour before, and from the start to the close. The scheduled start
of a low-tier match is approximate, so the last hour and the first of play can mix. A t-statistic is the mean of the makers'
result a match over its standard error across matches. Writes OUTDIR/tennis_low_tier.json."""
import sys, os, json, time, math, statistics, collections, datetime as dt, requests
OUT = sys.argv[1]; SERIES = sys.argv[2] if len(sys.argv) > 2 else "utr-games"
G = "https://gamma-api.polymarket.com"; D = "https://data-api.polymarket.com/v2/trades"; C = "https://clob.polymarket.com"
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"; NOW = time.time()

def get(url, **params):
    for a in range(5):
        try:
            r = s.get(url, params=params, timeout=60)
            if r.status_code == 200: return r.json()
        except requests.RequestException: pass
        time.sleep(1 + 2 * a)
    return None

def ts(x): return dt.datetime.fromisoformat(x.replace(" ", "T").replace("Z", "+00:00").replace("+00", "+00:00").replace("+00:00:00", "+00:00")).timestamp() if x else None

def events(closed):
    out, off = [], 0
    while True:
        page = get(G + "/events", series_slug=SERIES, closed=closed, limit=100, offset=off) or []
        out += page; off += len(page)
        if len(page) < 100: return out

matches = []
for e in events("true"):
    for m in e.get("markets") or []:
        v = json.loads(m.get("outcomePrices") or "[]")
        if len(v) == 2 and m.get("gameStartTime") and m.get("closedTime"):
            matches.append({"slug": m["slug"], "condition": m["conditionId"], "start": ts(m["gameStartTime"]), "closed": ts(m["closedTime"][:19] + "+00:00"),
                            "value": [float(v[0]), float(v[1])], "rate": ((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0,
                            "volume": float(m.get("volume") or 0), "type": m.get("sportsMarketType")})
matches.sort(key=lambda m: m["start"]); index = {m["condition"]: i for i, m in enumerate(matches)}
print(f"settled markets in {SERIES}: {len(matches)}; kinds {dict(collections.Counter(m['type'] for m in matches))}; "
      f"settled at neither 0 nor 1: {sum(1 for m in matches if m['value'][0] not in (0.0, 1.0))}", flush=True)

path = f"{OUT}/tape_{SERIES}.json"
if os.path.exists(path): tape = json.load(open(path))
else:
    tape, takers, conds = [], {}, list(index)
    for i in range(0, len(conds), 20):
        cursor = None
        while True:
            j = get(D, condition=",".join(conds[i:i + 20]), limit=500, takerOnly="true", **({"cursor": cursor} if cursor else {})) or {}
            for x in j.get("data") or []:
                tape.append([x["timestamp"], index[x["condition_id"]], x["outcome_index"], x["price"], x["size"], x["side"] == "BUY", takers.setdefault(x["proxy_wallet"], len(takers))])
            cursor = (j.get("pagination") or {}).get("next_cursor")
            if not j.get("data") or not cursor: break
        if i % 400 == 0: print("tape", i, len(tape), flush=True)
    tape.sort(); json.dump(tape, open(path, "w"))

SPLITS = ["over 1 h before the start", "last hour before", "start to close"]
per = [collections.defaultdict(lambda: [0.0, 0.0, 0.0, 0]) for _ in SPLITS]     # match -> taker dollars, shares, makers' result, fills
who = [collections.defaultdict(lambda: [0.0, 0.0]) for _ in SPLITS]             # taker -> dollars, own result after the fee
band = collections.defaultdict(lambda: [0.0, 0.0, 0.0])                         # before the start, by the price of what the taker ended up long
fees = [0.0, 0.0, 0.0]
for t, i, o, p, size, buy, taker in tape:
    m = matches[i]
    if t >= m["closed"]: continue
    k = 0 if t < m["start"] - 3600 else 1 if t < m["start"] else 2
    gain = size * ((m["value"][o] - p) if buy else (p - m["value"][o])); fee = size * m["rate"] * p * (1 - p)
    a = per[k][i]; a[0] += size * p; a[1] += size; a[2] -= gain; a[3] += 1
    w = who[k][taker]; w[0] += size * p; w[1] += gain - fee; fees[k] += fee
    if k < 2:
        long_p = p if buy else 1 - p
        b = band["under 0.30" if long_p < 0.3 else "0.30 to 0.70" if long_p < 0.7 else "0.70 and over"]; b[0] += size * long_p; b[1] += size; b[2] -= gain

days = (max(m["start"] for m in matches) - min(m["start"] for m in matches)) / 86400 + 1
traded = [i for i in range(len(matches)) if any(i in p for p in per)]
print(f"\nmatches {len(matches)} over {days:.0f} days ({len(matches) / days:.0f} a day), from {dt.datetime.fromtimestamp(matches[0]['start'], dt.UTC):%Y-%m-%d} "
      f"to {dt.datetime.fromtimestamp(matches[-1]['start'], dt.UTC):%Y-%m-%d}; with any taker fill before the close {len(traded)}; fee rate {dict(collections.Counter(m['rate'] for m in matches))}")
total = sum(a[0] for p in per for a in p.values()); by_match = collections.Counter()
for p in per:
    for i, a in p.items(): by_match[i] += a[0]
vals = sorted(by_match.values())
print(f"taker dollars (shares x price): ${total:,.0f}, ${total / days:,.0f} a day, ${total / len(matches):,.0f} a listed match; a traded match: median ${statistics.median(vals):,.0f}, "
      f"largest ${vals[-1]:,.0f} ({vals[-1] / total:.0%} of all), largest ten {sum(vals[-10:]) / total:.0%}; Gamma's volume for the same markets ${sum(m['volume'] for m in matches):,.0f}")
out = {"matches": len(matches), "days": days, "splits": {}}
print("\nMAKERS' RESULT AT SETTLEMENT (before any rebate), by when the taker traded")
for k, name in enumerate(SPLITS):
    rs = list(per[k].values())
    if not rs: continue
    usd = sum(a[0] for a in rs); shares = sum(a[1] for a in rs); res = [a[2] for a in rs]; tot = sum(res); n = len(res)
    tstat = statistics.mean(res) / (statistics.stdev(res) / math.sqrt(n)) if n > 2 else float("nan")
    big = max(res, key=abs); w = sorted(who[k].values(), reverse=True); top5 = w[:5]
    print(f"  {name:26s} matches {n:4d}, fills {sum(a[3] for a in rs):6d}, taker ${usd:9,.0f} (${usd / days:6,.0f} a day, median ${statistics.median(a[0] for a in rs):,.0f} a match), "
          f"makers ${tot:+9,.0f} = {100 * tot / shares:+.2f}c a share = {tot / usd:+.1%} of dollars, t {tstat:+.2f}, largest match ${big:+,.0f} ({abs(big) / sum(abs(x) for x in res):.0%} of the absolute sum); "
          f"takers paid fees ${fees[k]:,.0f}")
    print(f"  {'':26s} takers {len(w)}; the five with most dollars are {sum(x[0] for x in top5) / usd:.0%} of dollars and made ${sum(x[1] for x in top5):+,.0f} after the fee; the rest ${sum(x[1] for x in w[5:]):+,.0f}; "
          f"takers ahead {sum(1 for x in w if x[1] > 0)}, behind {sum(1 for x in w if x[1] < 0)}")
    out["splits"][name] = {"matches": n, "taker_usd": usd, "makers": tot, "cents_share": 100 * tot / shares, "t": tstat, "largest": big}
print("\nBEFORE THE START, by the price of the side the taker ended up long: taker dollars, makers' result, cents a share")
for name in ("under 0.30", "0.30 to 0.70", "0.70 and over"):
    b = band[name]
    if b[1]: print(f"  {name:14s} ${b[0]:9,.0f}  ${b[2]:+9,.0f}  {100 * b[2] / b[1]:+.2f}c")
both = [i for i in per[0] if True] + [i for i in per[1] if i not in per[0]]
pre = sorted(per[0].get(i, [0])[0] + per[1].get(i, [0])[0] for i in set(both))
print(f"matches with a taker fill before the start: {len(pre)} of {len(matches)}; dollars before the start a match: median ${statistics.median(pre) if pre else 0:,.0f}, "
      f"90th percentile ${pre[int(0.9 * len(pre))] if pre else 0:,.0f}, over $100: {sum(1 for x in pre if x > 100)}")

# the live books of matches that have not started
live = [m for e in events("false") for m in e.get("markets") or [] if m.get("gameStartTime") and ts(m["gameStartTime"]) > NOW and m.get("acceptingOrders")]
books = {}
toks = [(m, json.loads(m["clobTokenIds"])[0]) for m in live]
for i in range(0, len(toks), 100):
    try:
        for b in s.post(C + "/books", json=[{"token_id": t} for _, t in toks[i:i + 100]], timeout=60).json(): books[b["asset_id"]] = b
    except Exception as err: print("books read failed", err)
rowsL = []
for m, t in toks:
    b = books.get(t) or {}; bids = sorted(((float(x["price"]), float(x["size"])) for x in b.get("bids") or []), reverse=True); asks = sorted((float(x["price"]), float(x["size"])) for x in b.get("asks") or [])
    rowsL.append({"hours": (ts(m["gameStartTime"]) - NOW) / 3600, "bid": bids[0] if bids else None, "ask": asks[0] if asks else None,
                  "rewards": sum(float(c.get("rewardsDailyRate") or 0) for c in m.get("clobRewards") or []), "volume": float(m.get("volume") or 0)})
two = [r for r in rowsL if r["bid"] and r["ask"]]
print(f"\nLIVE BOOKS NOW ({dt.datetime.fromtimestamp(NOW, dt.UTC):%Y-%m-%d %H:%M} UTC): matches not started {len(rowsL)}, book read {len(books)}, two-sided {len(two)}, no bid or no ask {len(rowsL) - len(two)}; "
      f"reward dollars a day on them ${sum(r['rewards'] for r in rowsL):,.0f}; traded so far ${sum(r['volume'] for r in rowsL):,.0f}")
for label, rs in (("starting within 3 hours", [r for r in two if r["hours"] <= 3]), ("3 to 24 hours", [r for r in two if 3 < r["hours"] <= 24]), ("later", [r for r in two if r["hours"] > 24])):
    if not rs: continue
    sp = sorted(r["ask"][0] - r["bid"][0] for r in rs); size = [min(r["bid"][0] * r["bid"][1], r["ask"][0] * r["ask"][1]) for r in rs]
    print(f"  {label:24s} {len(rs):4d} two-sided: spread median {statistics.median(sp):.2f}, quartiles {sp[len(sp) // 4]:.2f} to {sp[3 * len(sp) // 4]:.2f}, 10c or less in {sum(1 for x in sp if x <= 0.101)}; "
          f"dollars at the best bid ${statistics.median(r['bid'][0] * r['bid'][1] for r in rs):,.0f} and best ask ${statistics.median(r['ask'][0] * r['ask'][1] for r in rs):,.0f} (medians)")
out["live"] = rowsL; json.dump(out, open(OUT + "/tennis_low_tier.json", "w"))
