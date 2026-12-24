"""Trial 46's rule read forward from the order book: what the tape could not say (PLAN.txt, "what the tape cannot say").
Usage: shadow.py read OUT.json            one read of the books, saved (read requests only: Gamma /events, CLOB POST /books)
       shadow.py score FILE.json [...]    settle saved reads against Gamma's outcomes and print the bets

read:  every open market in trial 46's numeric group (the same tags as follow.py) that was listed four days or more before
       its scheduled end and ends in 24 to 72 hours. For each side whose best ask is from 0.05 up to 0.30: the ask, the
       shares offered at it, the shares and dollars offered up to one cent above it, the fee rate, the market and its end.
       A side is saved once: a later read does not add a market side that an earlier file passed to it already holds
       (pass the earlier files after OUT.json).
score: one share at the ask plus the fee, held to settlement, for every saved side whose market has settled: bets, markets,
       events, cents a share with a standard error clustered by event, and dollars at a stake of $25 or what was offered
       within a cent if smaller. No order is sent and no money is used."""
import sys, json, time, math, collections, statistics, datetime as dt
import requests

G, C = "https://gamma-api.polymarket.com", "https://clob.polymarket.com"
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
NUMERIC = {"tweet counts": ("Tweet Markets",), "weather": ("Weather", "Temperature", "Daily Temperature"),
           "shares and indices": ("Stocks", "Equities", "Indices", "Earnings", "Finance"),
           "economy": ("Economy", "Fed", "Fed Rates", "Economic Policy", "Business")}
FIRST = ("Mentions", "Sports", "Esports", "Games", "Crypto", "Crypto Prices", "Bitcoin")   # tags follow.py reads before these families
ORDER = ("tweet counts", "weather", "shares and indices", "economy")                        # and its order among them


def ts(x):
    x = x.strip().replace(" ", "T").replace("Z", "+00:00")
    if x.endswith("+00"): x += ":00"
    if "+" not in x[10:]: x += "+00:00"
    return dt.datetime.fromisoformat(x[:-6].split(".")[0] + x[-6:]).timestamp()


def family(tags):
    """follow.py's order: mentions, tweet counts, weather, games, crypto, shares and indices, economy."""
    if "Mentions" in tags: return None
    if any(t in NUMERIC["tweet counts"] for t in tags): return "tweet counts"
    if any(t in NUMERIC["weather"] for t in tags): return "weather"
    if any(t in FIRST for t in tags): return None
    for name in ("shares and indices", "economy"):
        if any(t in NUMERIC[name] for t in tags): return name
    return None


def get(path, **params):
    for a in range(5):
        try:
            r = s.get(G + path, params=params, timeout=60)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None


def read(out, earlier):
    now = time.time(); iso = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    held = {(b["cond"], b["side"]) for f in earlier for b in json.load(open(f))["sides"]}
    markets = {}
    for lo in range(0, 8):      # event end dates from now to eight days out, a day at a time (Gamma serves no offset past 2,000)
        offset = 0
        while True:
            page = get("/events", closed="false", end_date_min=iso(now + lo * 86400), end_date_max=iso(now + (lo + 1) * 86400), limit=100, offset=offset)
            if not page: break
            for e in page:
                fam = family([t.get("label") for t in e.get("tags") or []])
                if not fam: continue
                for m in e.get("markets") or []:
                    try: t0, te = ts(m["startDate"]), ts(m["endDate"]); toks = json.loads(m["clobTokenIds"])
                    except Exception: continue
                    if m.get("closed") or not m.get("acceptingOrders") or te - t0 < 4 * 86400 or not 24 * 3600 <= te - now <= 72 * 3600: continue
                    markets[m["conditionId"]] = {"cond": m["conditionId"], "slug": m["slug"], "event": e["slug"], "family": fam, "end": te, "tokens": toks,
                                                 "fee": float((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0.0}
            offset += 100
            if len(page) < 100 or offset >= 2000: break
    ms = list(markets.values()); sides = []
    for i in range(0, len(ms), 100):
        chunk = ms[i:i + 100]
        books = s.post(C + "/books", json=[{"token_id": t} for m in chunk for t in m["tokens"]], timeout=60).json()
        book = {b["asset_id"]: b for b in books}
        for m in chunk:
            for idx, tok in enumerate(m["tokens"]):
                asks = sorted((float(l["price"]), float(l["size"])) for l in (book.get(tok) or {}).get("asks") or [])
                if not asks or not 0.05 <= asks[0][0] < 0.30 or (m["cond"], idx) in held: continue
                near = [(p, n) for p, n in asks if p <= asks[0][0] + 0.0101]
                sides.append({"cond": m["cond"], "slug": m["slug"], "event": m["event"], "family": m["family"], "end": m["end"], "side": idx, "fee": m["fee"],
                              "ask": asks[0][0], "shares": asks[0][1], "shares_1c": sum(n for _, n in near), "usd_1c": sum(p * n for p, n in near)})
    json.dump({"read": now, "markets": len(ms), "sides": sides}, open(out, "w"), indent=0)
    print(f"read {iso(now)}: {len(ms)} markets of the numeric group end in 24 to 72 hours; {len(sides)} sides are offered at 0.05 to 0.30 "
          f"({len(held)} held by earlier files left out)")
    if sides:
        fam = collections.Counter(b["family"] for b in sides)
        print("  by family:", dict(fam), "| median ask", statistics.median(b["ask"] for b in sides), "| median dollars offered within a cent $%.0f" % statistics.median(b["usd_1c"] for b in sides),
              "| sides with $25 or more within a cent:", sum(b["usd_1c"] >= 25 for b in sides))


def score(files):
    sides = [b for f in files for b in json.load(open(f))["sides"]]; conds = sorted({b["cond"] for b in sides}); out = {}
    for i in range(0, len(conds), 40):
        for m in get("/markets", condition_ids=conds[i:i + 40], limit=100, closed="true") or []:
            try: p = [float(x) for x in json.loads(m["outcomePrices"])]
            except Exception: continue
            if sorted(p) == [0.0, 1.0]: out[m["conditionId"]] = p
    bets = [(b, out[b["cond"]][b["side"]] - b["ask"] - b["fee"] * b["ask"] * (1 - b["ask"])) for b in sides if b["cond"] in out]
    print(f"{len(sides)} sides saved in {len(files)} reads; {len(bets)} have settled")
    if len(bets) < 2: return
    by = collections.defaultdict(list)
    for b, g in bets: by[b["event"]].append(g)
    n, k = len(bets), len(by); m = sum(g for _, g in bets) / n
    se = math.sqrt(k / (k - 1) * sum((sum(v) - m * len(v)) ** 2 for v in by.values())) / n if k > 1 else float("nan")
    money = sum(min(25.0, b["usd_1c"]) / b["ask"] * g for b, g in bets)
    print(f"  one share a side: {100 * m:+.2f}c a share (se {100 * se:.2f}, t {m / se if se else 0:+.2f}), {sum(g > 0 for _, g in bets)} of {n} won, "
          f"mean ask {statistics.mean(b['ask'] for b, _ in bets):.3f}, {k} events; at $25 or what was offered within a cent: ${money:+,.2f} on "
          f"${sum(min(25.0, b['usd_1c']) for b, _ in bets):,.0f}")
    fam = collections.defaultdict(list)
    for b, g in bets: fam[b["family"]].append(g)
    print("  by family: " + "; ".join(f"{f} {len(v)} sides {100 * statistics.mean(v):+.2f}c" for f, v in sorted(fam.items(), key=lambda kv: -len(kv[1]))))


if sys.argv[1] == "read": read(sys.argv[2], sys.argv[3:])
else: score(sys.argv[2:])
