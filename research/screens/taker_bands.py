"""Screen (idea 73, second pass, on fills): who is right in the days before a market ends, the taker or the resting side?
Usage: taker_bands.py OUTDIR SETTLED.jsonl [SETTLED.jsonl ...] [--games N]
       (SETTLED files are settled_census.py's; public Data API only; tapes cached in OUTDIR/tape)

calibration.py's first pass compared daily midpoints with outcomes and kept markets by their whole-life volume. Both lean the
same way: a midpoint of a wide book sits nearer 0.5 than the price anybody could trade, and a market that surprised traded
more, so it was kept more often. This pass uses prices that were paid and a window fixed by the calendar:
  every taker BUY from 72 to 24 hours before the market's scheduled end date (known when it lists), in markets listed at
  least four days before that date, at its fill price plus the fee, held to settlement.
A market that settled early has no fills in the window and adds nothing. All markets that are not games are read; of the games
(sports and esports, where the end date is the start of play) a fixed sample of N (default 8000, by a hash of the id).
The tape comes newest first and its time filters are ignored, so a market is paged back from its close; one that needs more
than 20 pages (10,000 fills) to reach the window is left out and counted.
Saves one row for each market and price band: [family, tags, series, event, slug, end, outcomes in the event, band,
shares, dollars paid, gain after the fee, fills]. Wallets are not read.
Prints, by family and by the price paid for the side bought: markets, events, dollars, gain, cents a share with a standard
error clustered by event, t, and the two halves by end date."""
import sys, json, gzip, os, time, math, zlib, collections, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import requests

args = sys.argv[1:]; GAMES = 8000
if "--games" in args: i = args.index("--games"); GAMES = int(args[i + 1]); del args[i:i + 2]
OUT, FILES = args[0], args[1:]
D = "https://data-api.polymarket.com/v2"; HEAD = {"User-Agent": "research-screen/0.1"}
os.makedirs(OUT + "/tape", exist_ok=True); FROM, TO, PAGES = 72 * 3600, 24 * 3600, 20
FAMILIES = [("mentions", ("Mentions",)), ("tweet counts", ("Tweet Markets",)), ("weather", ("Weather", "Temperature", "Daily Temperature")),
            ("games", ("Sports", "Esports", "Games")), ("crypto", ("Crypto", "Crypto Prices", "Bitcoin")),
            ("shares and indices", ("Stocks", "Equities", "Indices", "Earnings", "Finance")),
            ("economy", ("Economy", "Fed", "Fed Rates", "Economic Policy", "Business")), ("elections", ("Elections", "Global Elections", "US Election")),
            ("geopolitics", ("Geopolitics", "Middle East", "Ukraine", "World")), ("politics", ("Politics",)),
            ("tech and AI", ("Tech", "AI", "Science")), ("culture", ("Culture", "Pop Culture", "Movies", "Music", "Awards"))]
BANDS = [(0, .05), (.05, .15), (.15, .30), (.30, .50), (.50, .70), (.70, .85), (.85, .95), (.95, .99)]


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
    """Taker fills inside the window, or None when 20 pages do not reach it."""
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
print(f"markets listed four days or more before their end date and open 72 hours before it: {len(rows)} "
      f"({len(games)} games, of which {min(GAMES, len(games))} are read)", flush=True)
tapes = []
with ThreadPoolExecutor(32) as ex:
    for n, t in enumerate(ex.map(tape, rows)):
        tapes.append(t)
        if n % 2000 == 1999: print("tapes", n + 1, flush=True)

cells = []; missed = 0
for r, fills in zip(rows, tapes):
    if fills is None: missed += 1; continue
    rate = r["fee"] or 0; agg = collections.defaultdict(lambda: [0.0, 0.0, 0.0, 0])
    for t, price, size, idx in fills:
        if idx not in (0, 1) or t > r["t1"]: continue
        won = (r["yes"] == 1.0) == (idx == 0)
        for b, (lo, hi) in enumerate(BANDS):
            if lo <= price < hi:
                a = agg[b]; a[0] += size; a[1] += size * price; a[2] += size * ((1.0 if won else 0.0) - price - rate * price * (1 - price)); a[3] += 1
    for b, a in agg.items():
        cells.append([r["fam"], r["tags"], r["series"] or "", r["event"], r["slug"], r["te"], r["n_markets"], b, a[0], a[1], a[2], a[3]])
json.dump({"bands": BANDS, "cells": cells}, open(OUT + "/taker_bands.json", "w"))


def line(sel):
    by = collections.defaultdict(lambda: [0.0, 0.0])
    for c in sel: by[c[3]][0] += c[10]; by[c[3]][1] += c[8]
    k = len(by); shares = sum(v[1] for v in by.values()); gain = sum(v[0] for v in by.values())
    if k < 3 or not shares: return None
    m = gain / shares; se = math.sqrt(k / (k - 1) * sum((v[0] - m * v[1]) ** 2 for v in by.values())) / shares
    order = sorted(sel, key=lambda c: c[5]); h = len(order) // 2
    hm = [100 * sum(c[10] for c in part) / max(sum(c[8] for c in part), 1e-9) for part in (order[:h], order[h:])]
    return len({c[4] for c in sel}), k, sum(c[9] for c in sel), gain, 100 * m, 100 * se, m / se if se else 0, hm[0], hm[1]


lines = [f"Taker buys from 72 to 24 hours before the scheduled end, held to settlement, fee in. {len(rows)} markets read, {missed} left out "
         f"(window not reached in {PAGES} pages), {len({c[4] for c in cells})} with a fill in the window.", "",
         f"{'family':20} {'paid':10} {'mkts':>6} {'evts':>5} {'bought $':>11} {'gain $':>10} {'c/share':>8} {'se':>5} {'t':>6} {'half1':>7} {'half2':>7}"]
fams = ["all", "all but games"] + [f for f, _ in FAMILIES] + ["other"]
for fam in fams:
    sel_f = [c for c in cells if fam == "all" or c[0] == fam or (fam == "all but games" and c[0] != "games")]
    for b, (lo, hi) in enumerate(BANDS):
        x = line([c for c in sel_f if c[7] == b])
        if x and x[0] >= 20:
            lines.append(f"{fam:20} {lo:.2f}-{hi:.2f} {x[0]:6d} {x[1]:5d} {x[2]:11,.0f} {x[3]:+10,.0f} {x[4]:+8.2f} {x[5]:5.2f} {x[6]:+6.2f} {x[7]:+7.2f} {x[8]:+7.2f}")
    lines.append("")
lines.append("Tags (40 markets and 12 events or more in the cell), by t: the buyer of a long shot (under 0.30) and of a favourite (0.70 to 0.99)")
found = []; tags = collections.Counter(t for c in cells for t in set(c[1]))
for tag in [t for t, n in tags.items() if n >= 40]:
    for name, bs in (("under 0.30", (0, 1, 2)), ("0.70 to 0.99", (5, 6, 7))):
        x = line([c for c in cells if tag in c[1] and c[7] in bs])
        if x and x[0] >= 40 and x[1] >= 12: found.append((abs(x[6]), tag, name, x))
lines.append(f"({len(found)} tag and band pairs were looked at)")
for _, tag, name, x in sorted(found, reverse=True)[:30]:
    lines.append(f"{tag[:20]:20} {name:12} {x[0]:6d} {x[1]:5d} {x[2]:11,.0f} {x[3]:+10,.0f} {x[4]:+8.2f} {x[5]:5.2f} {x[6]:+6.2f} {x[7]:+7.2f} {x[8]:+7.2f}")
open(OUT + "/taker_bands.txt", "w").write("\n".join(lines) + "\n")
print("\n".join(lines))
