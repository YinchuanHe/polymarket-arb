"""Screen (idea 84): Polymarket's daily highest-temperature bins against Kalshi's prices for the same city and day.
Usage: kalshi_temps.py OUT.json            one read (read requests only: Gamma /events, CLOB POST /books, Kalshi's public /events)
       kalshi_temps.py score FILE.json ...  settle the prices a read called off against Polymarket's outcomes (Gamma /markets)

Kalshi's public API refuses after a few quick requests, so its series are read one every four seconds, waiting longer after
a refusal. For each US city both venues list, and each day both have open:
  - the station each venue settles on (Polymarket's is in its rules; Kalshi's in its own rules text),
  - every degree where both ladders have a boundary: the chance of "that degree or higher" from Kalshi's bid and ask, and
    what it costs on Polymarket to buy every bin above it, or every bin below it, at the asks with the taker's fee,
  - every bin the two share exactly: Polymarket's ask for Yes and for No against Kalshi's bid and ask.
A Polymarket price is called off when buying there costs less than Kalshi's BID for the same thing (the other venue would
pay more for it right now), by 2c or more. The read and what it called off are saved to OUT.json; score buys one share of each
leg of each call at the saved cost and holds it to Polymarket's settlement. Nothing is traded.
What the first read showed: the two venues do not settle on the same number even at the same airport. Polymarket takes the
highest hourly reading in the routine reports, Kalshi the day's maximum as The Weather Company reports it for the station.
Kalshi's ladder sat higher in every gap of the first read, so a gap in that direction is not by itself a mispricing."""
import sys, json, re, time, datetime as dt
import requests

G, C, K = "https://gamma-api.polymarket.com", "https://clob.polymarket.com", "https://api.elections.kalshi.com/trade-api/v2"
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
CITIES = {"nyc": "KXHIGHNY", "miami": "KXHIGHMIA", "los-angeles": "KXHIGHLAX", "chicago": "KXHIGHCHI", "denver": "KXHIGHDEN", "austin": "KXHIGHAUS",
          "houston": "KXHIGHTHOU", "dallas": "KXHIGHTDAL", "atlanta": "KXHIGHTATL", "seattle": "KXHIGHTSEA", "san-francisco": "KXHIGHTSFO"}


def score(files):
    import math, collections
    calls = [c for f in files for c in json.load(open(f)).get("calls") or []]; conds = sorted({l[0] for c in calls for l in c["legs"]}); yes = {}
    for i in range(0, len(conds), 40):
        for m in s.get(G + "/markets", params={"condition_ids": conds[i:i + 40], "limit": 100, "closed": "true"}, timeout=60).json():
            try: p = [float(x) for x in json.loads(m["outcomePrices"])]
            except Exception: continue
            if sorted(p) == [0.0, 1.0]: yes[m["conditionId"]] = p[0]
    done = [c for c in calls if all(l[0] in yes for l in c["legs"])]
    print(f"{len(calls)} calls saved in {len(files)} reads; {len(done)} have settled")
    if len(done) < 2: return
    gains = [(c["city"] + c["day"], sum((yes[l[0]] if l[1] == "yes" else 1 - yes[l[0]]) - l[2] for l in c["legs"]), c) for c in done]
    by = collections.defaultdict(list)
    for e, g, _ in gains: by[e].append(g)
    n, k = len(gains), len(by); m = sum(g for _, g, _ in gains) / n
    se = math.sqrt(k / (k - 1) * sum((sum(v) - m * len(v)) ** 2 for v in by.values())) / n if k > 1 else float("nan")
    print(f"  one share of every leg: {100 * m:+.2f}c a call (se {100 * se:.2f}, t {m / se if se else 0:+.2f}), {sum(g > 0 for _, g, _ in gains)} of {n} paid, {k} city-days; "
          f"the gap to Kalshi's bid was {100 * sum(c['edge'] for _, _, c in gains) / n:.1f}c at the mean")
    for same in (True, False):
        v = [g for _, g, c in gains if c["same_station"] == same]
        if v: print(f"  {'same airport on both venues' if same else 'different stations'}: {len(v)} calls, {100 * sum(v) / len(v):+.2f}c a call")


if sys.argv[1] == "score": score(sys.argv[2:]); sys.exit()
OUT = sys.argv[1]


def kalshi(series):
    for wait in (4, 20, 45, 90):
        time.sleep(wait)
        try: r = s.get(K + "/events", params={"series_ticker": series, "status": "open", "with_nested_markets": "true"}, timeout=40)
        except Exception: continue
        if r.status_code == 200: return r.json().get("events") or []
    return None


def num(m, key):
    v = m.get(key + "_dollars"); return float(v) if v not in (None, "") else (m.get(key) or 0) / 100.0


now = time.time(); iso = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"); poly = {}
for lo in range(0, 3):
    offset = 0
    while True:
        page = s.get(G + "/events", params={"closed": "false", "end_date_min": iso(now + lo * 86400), "end_date_max": iso(now + (lo + 1) * 86400), "limit": 100, "offset": offset}, timeout=60).json()
        for e in page:
            m = re.match(r"highest-temperature-in-(.+)-on-([a-z]+)-(\d+)-(\d{4})$", e["slug"])
            if m and m.group(1) in CITIES: poly[(m.group(1), f"{int(m.group(4)) % 100:02d}{m.group(2)[:3].upper()}{int(m.group(3)):02d}")] = e
        offset += 100
        if len(page) < 100 or offset >= 2000: break
print(f"Polymarket: {len(poly)} city-days open in the next three days for {len({c for c, _ in poly})} of {len(CITIES)} cities", flush=True)

pairs = []
for city in sorted({c for c, _ in poly}):
    events = kalshi(CITIES[city])
    if events is None: print(f"  {city}: Kalshi refused four times"); continue
    for e in events:
        day = e["event_ticker"].split("-")[-1]
        if (city, day) in poly: pairs.append((city, day, poly[(city, day)], e))
    print(f"  {city}: Kalshi {CITIES[city]} has {len(events)} open events", flush=True)

rows = []
for city, day, pe, ke in pairs:
    ms = [m for m in pe["markets"] if not m.get("closed")]; toks = {json.loads(m["clobTokenIds"])[0]: m for m in ms}
    books = {b["asset_id"]: b for b in s.post(C + "/books", json=[{"token_id": t} for t in toks], timeout=60).json()}
    pb = []
    for tok, m in toks.items():
        t = m.get("groupItemTitle") or ""; n = [int(x) for x in re.findall(r"-?\d+", t)]
        if "°F" not in t or not n: continue
        lo, hi = (-999, n[0]) if "below" in t else (n[0], 999) if "higher" in t else (n[0], n[-1])
        b = books.get(tok) or {}; bids = [float(x["price"]) for x in b.get("bids") or []]; asks = sorted((float(x["price"]), float(x["size"])) for x in b.get("asks") or [])
        pb.append({"lo": lo, "hi": hi, "bid": max(bids) if bids else None, "ask": asks[0][0] if asks else None, "ask_shares": asks[0][1] if asks else 0,
                   "fee": float((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0.0, "cond": m["conditionId"]})
    kb = []
    for m in ke.get("markets") or []:
        st, fl, cp = m.get("strike_type"), m.get("floor_strike"), m.get("cap_strike")
        lo, hi = (int(fl), int(cp)) if st == "between" else (-999, int(cp) - 1) if st == "less" else (int(fl) + 1, 999) if st == "greater" else (None, None)
        if lo is None: continue
        kb.append({"lo": lo, "hi": hi, "bid": num(m, "yes_bid"), "ask": num(m, "yes_ask"), "ticker": m["ticker"]})
    station = re.search(r"reported at (.+?) on ", pe.get("description") or ""); krule = ((ke.get("markets") or [{}])[0].get("rules_primary") or "")[:160]
    pcode = re.search(r"\(K([A-Z]{3})\)", station.group(1)) if station else None; kcode = re.search(r"\(CLI([A-Z]{3})\)", krule)
    rows.append({"city": city, "day": day, "read": now, "poly_slug": pe["slug"], "poly_station": station.group(1) if station else None, "kalshi_rule": krule,
                 "same_station": bool(pcode and kcode and pcode.group(1) == kcode.group(1)),
                 "poly": sorted(pb, key=lambda x: x["lo"]), "kalshi": sorted(kb, key=lambda x: x["lo"])})

cost = lambda b: None if b["ask"] is None else b["ask"] + b["fee"] * b["ask"] * (1 - b["ask"])
print(f"\ncity-days on both venues: {len(rows)}, {sum(r['same_station'] for r in rows)} of them on the same airport"); off = []; nb = nt = 0
call = lambda r, what, edge, legs: off.append({"city": r["city"], "day": r["day"], "same_station": r["same_station"], "what": what, "edge": edge, "legs": legs})
for r in rows:
    pb, kb = r["poly"], r["kalshi"]
    if not pb or not kb: continue
    print(f" {r['city']} {r['day']}: Polymarket settles on {r['poly_station']}; Kalshi: {r['kalshi_rule'][:110]}")
    cuts = sorted({b["lo"] for b in pb if b["lo"] > -999} & {b["lo"] for b in kb if b["lo"] > -999})
    for k in cuts:
        nt += 1; kbid = sum(b["bid"] for b in kb if b["lo"] >= k); kask = sum(b["ask"] for b in kb if b["lo"] >= k)
        kbid_lo = sum(b["bid"] for b in kb if b["hi"] < k)
        up = [cost(b) for b in pb if b["lo"] >= k]; dn = [cost(b) for b in pb if b["hi"] < k]
        pu = sum(up) if up and None not in up else None; pd = sum(dn) if dn and None not in dn else None
        line = f"   {k}F or higher: Kalshi bid {kbid:.2f} ask {kask:.2f} | Polymarket costs {pu if pu is None else round(pu, 3)} above, {pd if pd is None else round(pd, 3)} below"
        if pu is not None and kbid - pu >= 0.02: call(r, f"{k}F or higher", kbid - pu, [(b["cond"], "yes", cost(b)) for b in pb if b["lo"] >= k]); line += "  <-- above is cheap"
        if pd is not None and kbid_lo - pd >= 0.02: call(r, f"under {k}F", kbid_lo - pd, [(b["cond"], "yes", cost(b)) for b in pb if b["hi"] < k]); line += "  <-- below is cheap"
        print(line)
    for b in pb:
        k = next((x for x in kb if x["lo"] == b["lo"] and x["hi"] == b["hi"]), None)
        if not k: continue
        nb += 1; c = cost(b); no = None if b["bid"] is None else 1 - b["bid"]
        line = f"   bin {b['lo']} to {b['hi']}: Kalshi {k['bid']:.2f}/{k['ask']:.2f} | Polymarket {b['bid']}/{b['ask']}"
        if c is not None and k["bid"] - c >= 0.02: call(r, f"bin {b['lo']}-{b['hi']} yes", k["bid"] - c, [(b["cond"], "yes", c)]); line += "  <-- yes is cheap"
        if no is not None and (1 - k["ask"]) - no >= 0.02: call(r, f"bin {b['lo']}-{b['hi']} no", (1 - k["ask"]) - no, [(b["cond"], "no", no)]); line += "  <-- no is cheap"
        print(line)
print(f"\nshared boundaries {nt}, shared bins {nb}; Polymarket prices under Kalshi's bid by 2c or more: {len(off)}")
for o in off: print(f"  {o['city']} {o['day']} {o['what']}: {100 * o['edge']:.1f}c{'' if o['same_station'] else '  (different stations)'}")
json.dump({"read": now, "rows": rows, "calls": off}, open(OUT, "w"), indent=0)
