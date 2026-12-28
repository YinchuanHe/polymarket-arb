"""Screens (round 7, ideas 81, 82, 86, 87, 88): cuts of the taker tapes that taker_bands.py or tails/follow.py cached.
Usage: tape_cuts.py OUTDIR SETTLED.jsonl [SETTLED.jsonl ...]     (no network: only tapes already in OUTDIR/tape are read)

Every taker BUY from 72 to 24 hours before the scheduled end, held to settlement, the taker's fee in. Two means are printed:
  by dollars    every share counts once, so a few large fills carry the cell;
  by market     the cents a share of each market's fills in the cell, averaged over markets (equal shares in every market).
Standard errors are clustered by event. Groups are follow.py's: numeric (tweet counts, shares and indices, economy,
weather), crypto, deadline, the rest, games.

  SIZE      the dollars of the single fill: under $10, $10 to $100, $100 to $1,000, $1,000 or more       (ideas 81, 88)
  WEEKEND   fills on Saturday and Sunday (UTC) against the other days, outside games                      (idea 87)
  CULTURE   the culture family at 0.70 to 0.95                                                            (idea 82)
  GAMES     games by sport tag, and what the 0.95 to 0.99 cell holds                                      (idea 86)
A screen: it points, it is not a result."""
import sys, json, gzip, os, re, math, collections, statistics, datetime as dt

OUT, FILES = sys.argv[1], sys.argv[2:]
FROM = 72 * 3600
FAMILIES = [("mentions", ("Mentions",)), ("tweet counts", ("Tweet Markets",)), ("weather", ("Weather", "Temperature", "Daily Temperature")),
            ("games", ("Sports", "Esports", "Games")), ("crypto", ("Crypto", "Crypto Prices", "Bitcoin")),
            ("shares and indices", ("Stocks", "Equities", "Indices", "Earnings", "Finance")),
            ("economy", ("Economy", "Fed", "Fed Rates", "Economic Policy", "Business")), ("elections", ("Elections", "Global Elections", "US Election")),
            ("geopolitics", ("Geopolitics", "Middle East", "Ukraine", "World")), ("politics", ("Politics",)),
            ("tech and AI", ("Tech", "AI", "Science")), ("culture", ("Culture", "Pop Culture", "Movies", "Music", "Awards"))]
NUMERIC = ("tweet counts", "shares and indices", "economy", "weather")
DEADLINE = r"-by-|-before-20\d\d|-before-(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|-in-20\d\d$"
BANDS = [("0.05-0.30", .05, .30), ("0.30-0.70", .30, .70), ("0.70-0.85", .70, .85), ("0.85-0.95", .85, .95), ("0.95-0.99", .95, .99)]
SIZES = [("under $10", 0, 10), ("$10-$100", 10, 100), ("$100-$1,000", 100, 1000), ("$1,000 or more", 1000, 1e18)]
SPORTS = ("NBA", "NFL", "MLB", "NHL", "Soccer", "Tennis", "Esports", "UFC", "Cricket", "Golf", "NCAA", "Formula 1", "Boxing", "Basketball", "Football", "Baseball", "Hockey")


def ts(x):
    x = x.strip().replace(" ", "T").replace("Z", "+00:00")
    if x.endswith("+00"): x += ":00"
    if "+" not in x[10:]: x += "+00:00"
    return dt.datetime.fromisoformat(x[:-6].split(".")[0] + x[-6:]).timestamp()


def family(tags):
    for name, labels in FAMILIES:
        if any(t in labels for t in tags): return name
    return "other"


def group(r):
    if r["fam"] == "games": return "games"
    if r["fam"] in NUMERIC: return "numeric"
    if r["fam"] == "crypto": return "crypto"
    if re.search(DEADLINE, r["slug"]): return "deadline"
    return "the rest"


rows = {}
for f in FILES:
    for l in open(f):
        try: r = json.loads(l); r["t0"], r["t1"], r["te"] = ts(r["start"]), ts(r["closed"]), ts(r["end"])
        except Exception: continue
        if r["te"] - r["t0"] >= 4 * 86400 and r["t1"] >= r["te"] - FROM: r["fam"] = family(r["tags"]); r["grp"] = group(r); rows[r["cond"]] = r

# one record a market and key: key -> {market: [shares, dollars, gain, event, end]}
cells = collections.defaultdict(dict); read = 0; examples = collections.defaultdict(list)
for r in rows.values():
    path = f"{OUT}/tape/{r['cond']}.json.gz"
    if not os.path.exists(path): continue
    fills = json.load(gzip.open(path, "rt"))
    if fills is None: continue
    read += 1; rate = r["fee"] or 0
    for t, price, size, idx in fills:
        if idx not in (0, 1) or t > r["t1"]: continue
        band = next((b for b, lo, hi in BANDS if lo <= price < hi), None)
        if band is None: continue
        won = (r["yes"] == 1.0) == (idx == 0); usd = size * price
        gain = size * ((1.0 if won else 0.0) - price - rate * price * (1 - price))
        sz = next(s for s, lo, hi in SIZES if lo <= usd < hi)
        day = "weekend" if dt.datetime.fromtimestamp(t, dt.timezone.utc).weekday() >= 5 else "weekday"
        keys = [("size", r["grp"], band, sz), ("all", r["grp"], band)]
        if r["grp"] != "games": keys += [("size", "all but games", band, sz), ("day", "all but games", band, day), ("day", r["grp"], band, day), ("fam", r["fam"], band)]
        if r["fam"] == "culture" and 0.70 <= price < 0.95: keys.append(("culture", "0.70-0.95"))
        if r["grp"] == "games":
            for tag in r["tags"]:
                if tag in SPORTS: keys.append(("sport", tag, band))
            if band == "0.95-0.99": examples[r["slug"]].append(usd)
        for k in keys:
            a = cells[k].setdefault(r["cond"], [0.0, 0.0, 0.0, r["event"], r["te"]])
            a[0] += size; a[1] += usd; a[2] += gain


def stats(cell):
    """(markets, events, dollars, c/share by dollars, t, c/share by market, t, half 1 and 2 by market)"""
    ms = list(cell.values()); ev = collections.defaultdict(lambda: [0.0, 0.0, 0.0, 0])
    for sh, usd, g, e, te in ms: v = ev[e]; v[0] += g; v[1] += sh; v[2] += g / sh; v[3] += 1
    k, n = len(ev), len(ms)
    if k < 8: return None
    shares = sum(v[1] for v in ev.values()); m = sum(v[0] for v in ev.values()) / shares
    se = math.sqrt(k / (k - 1) * sum((v[0] - m * v[1]) ** 2 for v in ev.values())) / shares
    q = sum(v[2] for v in ev.values()) / n
    sq = math.sqrt(k / (k - 1) * sum((v[2] - q * v[3]) ** 2 for v in ev.values())) / n
    order = sorted(ms, key=lambda x: x[4]); h = n // 2
    hq = [100 * statistics.mean(x[2] / x[0] for x in part) for part in (order[:h], order[h:])]
    return n, k, sum(x[1] for x in ms), 100 * m, m / se if se else 0, 100 * q, q / sq if sq else 0, hq[0], hq[1]


HEAD = f"{'mkts':>6} {'evts':>5} {'bought $':>12} | {'by $ c/sh':>9} {'t':>6} | {'by mkt c/sh':>11} {'t':>6} {'half1':>7} {'half2':>7}"


def row(label, key):
    x = stats(cells.get(key, {}))
    return f"{label:34} " + (f"{x[0]:6d} {x[1]:5d} {x[2]:12,.0f} | {x[3]:+9.2f} {x[4]:+6.2f} | {x[5]:+11.2f} {x[6]:+6.2f} {x[7]:+7.2f} {x[8]:+7.2f}" if x else "too few events")


out = [f"Cuts of taker buys 72 to 24 hours before the scheduled end, fee in. {read} markets with a tape read.", ""]
out += ["SIZE OF THE FILL (ideas 81 and 88)", f"{'group, price paid, fill':34} " + HEAD]
for g in ("all but games", "numeric", "crypto", "deadline", "the rest", "games"):
    for b, _, _ in BANDS:
        if b == "0.30-0.70": continue
        for s, _, _ in SIZES: out.append(row(f"{g[:13]:13} {b} {s}", ("size", g, b, s)))
    out.append("")
out += ["WEEKEND AGAINST WEEKDAY (idea 87)", f"{'group, price paid, day':34} " + HEAD]
for g in ("all but games", "numeric", "crypto", "deadline", "the rest"):
    for b, _, _ in BANDS:
        for d in ("weekday", "weekend"): out.append(row(f"{g[:13]:13} {b} {d}", ("day", g, b, d)))
    out.append("")
out += ["CULTURE AT 0.70 TO 0.95 (idea 82)", f"{'':34} " + HEAD, row("culture 0.70-0.95", ("culture", "0.70-0.95")), ""]
out += ["FAMILIES OUTSIDE GAMES, every band", f"{'family, price paid':34} " + HEAD]
for f in [f for f, _ in FAMILIES if f != "games"] + ["other"]:
    for b, _, _ in BANDS: out.append(row(f"{f[:20]:20} {b}", ("fam", f, b)))
out += ["", "GAMES BY SPORT TAG (idea 86)", f"{'sport, price paid':34} " + HEAD]
for b, _, _ in BANDS: out.append(row(f"{'all games':20} {b}", ("all", "games", b)))
for tag in SPORTS:
    for b, _, _ in BANDS:
        if stats(cells.get(("sport", tag, b), {})): out.append(row(f"{tag[:20]:20} {b}", ("sport", tag, b)))
top = sorted(examples.items(), key=lambda kv: -sum(kv[1]))[:25]
out += ["", f"Games at 0.95 to 0.99: {len(examples)} markets; the 25 with the most dollars (slug, dollars, fills)"]
out += [f"  {k[:90]:90} {sum(v):10,.0f} {len(v):5d}" for k, v in top]
open(OUT + "/tape_cuts.txt", "w").write("\n".join(out) + "\n"); print("\n".join(out))
