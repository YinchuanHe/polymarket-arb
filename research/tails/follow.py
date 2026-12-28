"""Trials 46 and 47 (PLAN.txt): cheap sides in the last days of a market, bought as a follower, not as the first taker.
Usage: follow.py OUTDIR SETTLED.jsonl [SETTLED.jsonl ...] [--games 0]
       (SETTLED files are research/screens/settled_census.py's; public Data API only; tapes cached in OUTDIR/tape in
        research/screens/taker_bands.py's form, so that script's cache can be reused)

Window: 72 to 24 hours before the market's scheduled end date; markets listed at least four days before it.
Signal: the first taker buy of a side in the window at a price inside the band.
Bet:    the next taker buy of the same side at least 600 seconds after the signal, still in the window, at a price no higher
        than the signal's: one share at that later price plus the fee, held to settlement. No such fill, no bet.
        A stale quote that one fast account lifted once gives no bet; a price that was paid again ten minutes later does.
One bet at most for each side of a market. Groups (by Gamma tags, as in taker_bands.py):
  numeric   tweet counts, shares and indices, economy, weather                         (trial 46)
  deadline  "... by <date>", "before <year>", "in <year>" markets outside games, crypto prices and weather   (trial 47)
  crypto, games, the rest                                                              (printed for comparison, not trials)
Prints for each group and band: bets, markets, events, mean price paid, cents a share after the fee with a standard error
clustered by event, t, the two halves by end date, the same with 1c added to every price, bets a week, the median dollars
of the fill followed, and the dollars made at a stake of $25 or the fill's own dollars if smaller."""
import sys, json, gzip, os, re, time, math, zlib, collections, statistics, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import requests

args = sys.argv[1:]; GAMES = 0
if "--games" in args: i = args.index("--games"); GAMES = int(args[i + 1]); del args[i:i + 2]
ONLY = CUSTOM = None                                   # trial 50: --only FAMILY reads that family alone, --bands lo-hi,lo-hi sets the bands (the first is the trial's)
if "--only" in args: i = args.index("--only"); ONLY = args[i + 1]; del args[i:i + 2]
if "--bands" in args: i = args.index("--bands"); CUSTOM = [tuple(float(v) for v in b.split("-")) for b in args[i + 1].split(",")]; del args[i:i + 2]
OUT, FILES = args[0], args[1:]
D = "https://data-api.polymarket.com/v2"; HEAD = {"User-Agent": "research-screen/0.1"}
os.makedirs(OUT + "/tape", exist_ok=True); FROM, TO, PAGES, WAIT = 72 * 3600, 24 * 3600, 20, 600
FAMILIES = [("mentions", ("Mentions",)), ("tweet counts", ("Tweet Markets",)), ("weather", ("Weather", "Temperature", "Daily Temperature")),
            ("games", ("Sports", "Esports", "Games")), ("crypto", ("Crypto", "Crypto Prices", "Bitcoin")),
            ("shares and indices", ("Stocks", "Equities", "Indices", "Earnings", "Finance")),
            ("economy", ("Economy", "Fed", "Fed Rates", "Economic Policy", "Business")), ("elections", ("Elections", "Global Elections", "US Election")),
            ("geopolitics", ("Geopolitics", "Middle East", "Ukraine", "World")), ("politics", ("Politics",)),
            ("tech and AI", ("Tech", "AI", "Science")), ("culture", ("Culture", "Pop Culture", "Movies", "Music", "Awards"))]
NUMERIC = ("tweet counts", "shares and indices", "economy", "weather")
DEADLINE = r"-by-|-before-20\d\d|-before-(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|-in-20\d\d$"
BANDS = [(0.05, 0.15), (0.15, 0.30), (0.01, 0.05), (0.05, 0.30)]     # the last is the trials' band; the others are printed beside it
if CUSTOM: BANDS = CUSTOM


def ts(x):
    x = x.strip().replace(" ", "T").replace("Z", "+00:00")
    if x.endswith("+00"): x += ":00"
    if "+" not in x[10:]: x += "+00:00"
    return dt.datetime.fromisoformat(x[:-6].split(".")[0] + x[-6:]).timestamp()


def family(tags):
    for name, labels in FAMILIES:
        if any(t in labels for t in tags): return name
    return "other"


def get(url, params):
    for a in range(5):
        try:
            r = requests.get(url, params=params, timeout=40, headers=HEAD)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + a)
    return None


def tape(r):
    """Taker buys inside the window, newest first, or None when 20 pages do not reach it."""
    path = f"{OUT}/tape/{r['cond']}.json.gz"
    if os.path.exists(path): return json.load(gzip.open(path, "rt"))
    lo, hi = r["te"] - FROM, r["te"] - TO; fills, cursor, reached = [], None, False
    for _ in range(PAGES):
        j = get(D + "/trades", {"condition": r["cond"], "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})}) or {}
        d = j.get("data") or []
        fills += [[x["timestamp"], x["price"], x["size"], x.get("outcome_index")] for x in d if x["side"] == "BUY" and lo <= x["timestamp"] <= hi]
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not d or not cursor or d[-1]["timestamp"] < lo: reached = True; break
    out = fills if reached else None
    with gzip.open(path + ".part", "wt") as f: json.dump(out, f)
    os.replace(path + ".part", path)
    return out


rows = {}
for f in FILES:
    for l in open(f):
        try: r = json.loads(l); r["t0"], r["t1"], r["te"] = ts(r["start"]), ts(r["closed"]), ts(r["end"])
        except Exception: continue
        if r["te"] - r["t0"] >= 4 * 86400 and r["t1"] >= r["te"] - FROM: r["fam"] = family(r["tags"]); rows[r["cond"]] = r
games = sorted((r for r in rows.values() if r["fam"] == "games"), key=lambda r: zlib.crc32(r["cond"].encode()))
rows = [r for r in rows.values() if r["fam"] != "games"] + games[:GAMES]
if ONLY: rows = [r for r in rows if r["fam"] == ONLY]
print(f"markets listed four days or more before their end date and open 72 hours before it: {len(rows)} ({min(GAMES, len(games))} of {len(games)} games)", flush=True)
tapes = []
with ThreadPoolExecutor(32) as ex:
    for n, t in enumerate(ex.map(tape, rows)):
        tapes.append(t)
        if n % 2000 == 1999: print("tapes", n + 1, flush=True)


def groups(r):
    if ONLY: return [ONLY[:9]]
    g = []
    if r["fam"] in NUMERIC: g.append("numeric")
    if re.search(DEADLINE, r["slug"]) and r["fam"] not in ("games", "crypto", "weather"): g.append("deadline")
    if r["fam"] in ("crypto", "games"): g.append(r["fam"])
    if not g: g.append("the rest")
    return g


bets = []; missed = 0   # (groups, band, event, market, end, price, gain a share, dollars of the fill followed, family)
for r, fills in zip(rows, tapes):
    if fills is None: missed += 1; continue
    rate = r["fee"] or 0; g = groups(r)
    for idx in (0, 1):
        side = sorted((x for x in fills if x[3] == idx and x[0] <= r["t1"]), key=lambda x: x[0])
        won = (r["yes"] == 1.0) == (idx == 0)
        for b, (lo, hi) in enumerate(BANDS):
            sig = next((x for x in side if lo <= x[1] < hi), None)
            if not sig: continue
            ours = next((x for x in side if x[0] >= sig[0] + WAIT and x[1] <= sig[1]), None)
            if not ours: continue
            q = ours[1]
            bets.append((g, b, r["event"], r["cond"], r["te"], q, (1.0 if won else 0.0) - q - rate * q * (1 - q), q * ours[2], r["fam"], r["slug"]))
json.dump(bets, open(OUT + "/bets.json", "w"))


def line(sel, extra=0.0):
    by = collections.defaultdict(list)
    for x in sel: by[x[2]].append(x[6] - extra)
    n, k = len(sel), len(by)
    if k < 5: return None
    m = sum(sum(v) for v in by.values()) / n
    se = math.sqrt(k / (k - 1) * sum((sum(v) - m * len(v)) ** 2 for v in by.values())) / n
    return 100 * m, 100 * se, (m / se if se else 0)


ends = [x[4] for x in bets]; weeks = max((max(ends) - min(ends)) / 604800, 1) if ends else 1
lines = [f"{len(rows)} markets read, {missed} left out (window not reached in {PAGES} pages); end dates "
         f"{dt.datetime.fromtimestamp(min(ends), dt.timezone.utc):%Y-%m-%d} to {dt.datetime.fromtimestamp(max(ends), dt.timezone.utc):%Y-%m-%d}." if ends else "no bets", "",
         f"{'group':9} {'band':9} {'bets':>5} {'mkts':>5} {'evts':>5} {'price':>6} {'c/share':>8} {'se':>5} {'t':>6} {'half1':>7} {'half2':>7} {'+1c':>7} {'t':>6} {'won':>5} {'bets/wk':>8} {'fill $':>7} {'$ at 25':>8}"]
for g in ((ONLY[:9],) if ONLY else ("numeric", "deadline", "crypto", "the rest", "games")):
    for b, (lo, hi) in enumerate(BANDS):
        sel = [x for x in bets if g in x[0] and x[1] == b]; x = line(sel)
        if not x: continue
        order = sorted(sel, key=lambda v: v[4]); h = len(order) // 2
        hm = [100 * statistics.mean(v[6] for v in part) for part in (order[:h], order[h:])]; y = line(sel, 0.01)
        money = sum(min(25.0, v[7]) / v[5] * v[6] for v in sel)
        lines.append(f"{g:9} {lo:.2f}-{hi:.2f} {len(sel):5d} {len({v[3] for v in sel}):5d} {len({v[2] for v in sel}):5d} {statistics.mean(v[5] for v in sel):6.3f} "
                     f"{x[0]:+8.2f} {x[1]:5.2f} {x[2]:+6.2f} {hm[0]:+7.2f} {hm[1]:+7.2f} {y[0]:+7.2f} {y[2]:+6.2f} {sum(v[6] > 0 for v in sel):5d} {len(sel) / weeks:8.1f} "
                     f"{statistics.median(v[7] for v in sel):7.0f} {money:+8.0f}")
    lines.append("")
TRIAL = 0 if CUSTOM else 3
for g in ((ONLY[:9],) if ONLY else ("numeric", "deadline")):
    sel = [x for x in bets if g in x[0] and x[1] == TRIAL]
    fam = collections.defaultdict(list)
    for v in sel: fam[v[8]].append(v)
    lines.append(f"{g}, band {BANDS[TRIAL][0]:.2f}-{BANDS[TRIAL][1]:.2f}, by family: " + "; ".join(
        f"{k} {len(v)} bets {100 * statistics.mean(z[6] for z in v):+.2f}c" for k, v in sorted(fam.items(), key=lambda kv: -len(kv[1]))))
    ev = collections.defaultdict(float)
    for v in sel: ev[v[2]] += v[6]
    top = sorted(ev.items(), key=lambda kv: -abs(kv[1]))[:5]
    lines.append(f"{g}: largest events by gain in shares: " + "; ".join(f"{k[:40]} {v:+.2f}" for k, v in top))
    if top:
        x = line([v for v in sel if v[2] != top[0][0]])
        if x: lines.append(f"{g}: without the largest event {x[0]:+.2f}c a share (se {x[1]:.2f}, t {x[2]:+.2f})")
open(OUT + "/result.txt", "w").write("\n".join(lines) + "\n")
print("\n".join(lines))
