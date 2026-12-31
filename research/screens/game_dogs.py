"""Screen (idea 96): in games, does the buyer of the cheaper side come out ahead, and when?
Usage: game_dogs.py OUTDIR SETTLED.jsonl [SETTLED.jsonl ...]   (reads the tapes last_days.py cached in OUTDIR/all; Gamma /markets
                                                              for each game's start time and market type, cached in OUTDIR/games.json)

last_days.py's cut of resting bids showed, in games and by market, the maker who ends up with the dearer side losing about 2c
a share and the maker with the cheaper side making it. This is the taker's side of that, which is the side that can be
traded with certainty: every taker BUY, at the price paid, the fee in, held to settlement. Cut by
  when    72 to 24 hours before the start, 24 hours to 1 hour before, the last hour, and in play (after the start time)
  price   of the side bought
  type    moneyline, totals, spreads, the rest
  size    the market's lifetime volume: under $50,000, $50,000 to $500,000, more
Two means: by dollars, and by market (each market's cents a share in the cell, averaged). Standard errors by event.
The tapes start 72 hours before the market's scheduled end, which for most games is the start time; a game whose end date
is days after it was played (tennis) has no tape before its start and falls out. A screen: it points, it is not a result."""
import sys, json, gzip, os, time, math, collections, statistics, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import requests

OUT, FILES = sys.argv[1], sys.argv[2:]; G = "https://gamma-api.polymarket.com"; s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
BANDS = [("0.05-0.15", .05, .15), ("0.15-0.30", .15, .30), ("0.30-0.50", .30, .50), ("0.50-0.70", .50, .70), ("0.70-0.85", .70, .85), ("0.85-0.95", .85, .95)]
WHEN = ("72 to 24 h before", "24 to 1 h before", "the last hour", "in play")


def ts(x):
    x = x.strip().replace(" ", "T").replace("Z", "+00:00")
    if x.endswith("+00"): x += ":00"
    if "+" not in x[10:]: x += "+00:00"
    return dt.datetime.fromisoformat(x[:-6].split(".")[0] + x[-6:]).timestamp()


def games(conds):
    path = OUT + "/games.json"
    if os.path.exists(path): return json.load(open(path))
    def get(chunk):
        for a in range(5):
            try:
                r = s.get(G + "/markets", params={"condition_ids": chunk, "limit": 100, "closed": "true"}, timeout=60)
                if r.status_code == 200: return [(m["conditionId"], m.get("gameStartTime"), m.get("sportsMarketType")) for m in r.json()]
            except Exception: pass
            time.sleep(1 + 2 * a)
        return []
    res = {}
    with ThreadPoolExecutor(8) as ex:
        for rows in ex.map(get, [conds[i:i + 40] for i in range(0, len(conds), 40)]):
            for c, g, t in rows: res[c] = [g, t]
    json.dump(res, open(path, "w")); return res


def line(label, recs):
    """recs: market -> [shares, dollars, gain, event]"""
    if len(recs) < 30: return f"  {label:52} {len(recs):6} mkts"
    ev = collections.defaultdict(lambda: [0.0, 0.0, 0.0, 0])
    for n, usd, g, e in recs.values(): v = ev[e]; v[0] += usd; v[1] += g; v[2] += g / n; v[3] += 1
    k, m = len(ev), len(recs); usd = sum(v[0] for v in ev.values()); r = sum(v[1] for v in ev.values()) / usd
    se = math.sqrt(k / (k - 1) * sum((v[1] - r * v[0]) ** 2 for v in ev.values())) / usd
    q = sum(v[2] for v in ev.values()) / m; sq = math.sqrt(k / (k - 1) * sum((v[2] - q * v[3]) ** 2 for v in ev.values())) / m
    return f"  {label:52} {m:6} mkts {k:5} events ${usd:12,.0f}  {100 * r:+6.2f}% of dollars (t {r / se if se else 0:+5.2f})   by market {100 * q:+6.2f}c a share (t {q / sq if sq else 0:+5.2f})"


rows = {}
for f in FILES:
    for l in open(f):
        r = json.loads(l)
        if any(t in ("Sports", "Esports", "Games") for t in r["tags"]): rows[r["cond"]] = r
info = games(sorted(rows)); cells = collections.defaultdict(dict); used = 0
for c, r in rows.items():
    g = info.get(c); path = f"{OUT}/all/{c}.json.gz"
    if not g or not g[0] or not os.path.exists(path): continue
    t = json.load(gzip.open(path, "rt"))
    if not t: continue
    try: start, closed = ts(g[0]), ts(r["closed"])
    except Exception: continue
    kind = g[1] if g[1] in ("moneyline", "totals", "spreads") else "the rest"; rate = r["fee"] or 0; used += 1
    size = "under $50,000" if r["volume"] < 50000 else "$50,000 to $500,000" if r["volume"] < 500000 else "$500,000 or more"
    for when, p, n, idx, buy in t:
        if not buy or idx not in (0, 1) or when > closed: continue
        band = next((b for b, lo, hi in BANDS if lo <= p < hi), None)
        if band is None: continue
        lead = start - when; w = WHEN[0] if lead >= 86400 else WHEN[1] if lead >= 3600 else WHEN[2] if lead >= 0 else WHEN[3]
        won = 1.0 if (r["yes"] == 1.0) == (idx == 0) else 0.0; gain = n * (won - p - rate * p * (1 - p))
        for key in ((w, band), (w, band, kind), (w, band, size), ("before the start", band) if lead >= 0 else None, ("before the start", band, kind) if lead >= 0 else None,
                    ("before the start", band, size) if lead >= 0 else None):
            if key is None: continue
            a = cells[key].setdefault(c, [0.0, 0.0, 0.0, r["event"]]); a[0] += n; a[1] += n * p; a[2] += gain
print(f"games with a start time and a tape: {used} of {len(rows)}. Taker buys, fee in, held to settlement.")

# Can it be followed? By side of a market, before the start: the first taker buy at 0.05 to 0.30, then every later buy of
# that side before the start, at whatever it paid. The first buyer may have found one order left at a wrong price; the
# later ones paid what the book offered after that could be seen.
first, later, count = {}, {}, collections.defaultdict(dict)
for c, r in rows.items():
    g = info.get(c); path = f"{OUT}/all/{c}.json.gz"
    if not g or not g[0] or not os.path.exists(path): continue
    t = json.load(gzip.open(path, "rt"))
    if not t: continue
    try: start = ts(g[0])
    except Exception: continue
    rate = r["fee"] or 0
    for side in (0, 1):
        buys = sorted((x for x in t if x[4] and x[3] == side and x[0] < start), key=lambda x: x[0]); i = next((j for j, x in enumerate(buys) if .05 <= x[1] < .30), None)
        if i is None: continue
        won = 1.0 if (r["yes"] == 1.0) == (side == 0) else 0.0; gain = lambda x: x[2] * (won - x[1] - rate * x[1] * (1 - x[1]))
        f = buys[i]; rest = buys[i + 1:]; inband = [x for x in buys if .05 <= x[1] < .30]
        first[(c, side)] = [f[2], f[2] * f[1], gain(f), r["event"]]
        if rest: later[(c, side)] = [sum(x[2] for x in rest), sum(x[2] * x[1] for x in rest), sum(gain(x) for x in rest), r["event"]]
        k = "one buy in the band" if len(inband) == 1 else "2 to 5 buys in the band" if len(inband) <= 5 else "6 or more buys in the band"
        count[k][(c, side)] = [sum(x[2] for x in inband), sum(x[2] * x[1] for x in inband), sum(gain(x) for x in inband), r["event"]]
print("\nCAN IT BE FOLLOWED? Sides bought at 0.05 to 0.30 before the start")
print(line("the first buy in the band", first)); print(line("every later buy of that side, at its own price", later))
for k in ("one buy in the band", "2 to 5 buys in the band", "6 or more buys in the band"): print(line(k, count[k]))
for w in WHEN + ("before the start",):
    print(f"\n{w.upper()}")
    for b, _, _ in BANDS: print(line(f"{b}", cells[(w, b)]))
for w in ("before the start", "in play"):
    for cut in (("moneyline", "totals", "spreads", "the rest"), ("under $50,000", "$50,000 to $500,000", "$500,000 or more")):
        print(f"\n{w.upper()}, by {'type' if cut[0] == 'moneyline' else 'volume'}")
        for x in cut:
            for b, _, _ in BANDS: print(line(f"{x:22} {b}", cells[(w, b, x)]))
