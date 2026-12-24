"""Screen (idea 73): are prices right, family by family? A market's price a week after it lists, against how it settled.
Usage: calibration.py OUTDIR SETTLED.jsonl [SETTLED.jsonl ...] [--min-volume 20000] [--day 7]
       (SETTLED files are settled_census.py's; public Data API only; prices cached in OUTDIR/prices.jsonl)

The cut is fixed by the listing, not by the ending, so it uses nothing a trader would not have had: the daily price whose day
ended DAY days after the market's start. Kept: markets that lived at least two days past the cut and traded MIN_VOLUME or more.
Prints, for each family and each price band, the number of markets and events, the mean of (outcome - price) in cents with a
standard error clustered by event, the same in the earlier and the later half of the listing dates, and what one dollar on the
cheaper-looking side would have made before the spread and the fee. A price here is a daily midpoint, not a fill: a screen."""
import sys, json, time, math, collections, datetime as dt, os, statistics
from concurrent.futures import ThreadPoolExecutor
import requests

args = sys.argv[1:]; MINV = 20000.0; DAY = 7
if "--min-volume" in args: i = args.index("--min-volume"); MINV = float(args[i + 1]); del args[i:i + 2]
if "--day" in args: i = args.index("--day"); DAY = int(args[i + 1]); del args[i:i + 2]
OUT, FILES = args[0], args[1:]
D = "https://data-api.polymarket.com/v2"; s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
FAMILIES = [("mentions", ("Mentions",)), ("weather", ("Weather", "Temperature")), ("sports", ("Sports", "Esports", "Games")),
            ("crypto", ("Crypto", "Crypto Prices", "Bitcoin")), ("shares and indices", ("Stocks", "Equities", "Indices", "Earnings", "Finance")),
            ("economy", ("Economy", "Fed", "Fed Rates", "Economic Policy", "Business")), ("elections", ("Elections", "Global Elections")),
            ("geopolitics", ("Geopolitics", "Middle East", "Ukraine", "World")), ("politics", ("Politics",)),
            ("tech and AI", ("Tech", "AI", "Science")), ("culture", ("Culture", "Pop Culture", "Movies", "Music", "Awards"))]
BANDS = [(0, .05), (.05, .15), (.15, .30), (.30, .50), (.50, .70), (.70, .85), (.85, .95), (.95, 1.001)]


def ts(x):
    x = x.strip().replace(" ", "T").replace("Z", "+00:00")
    if x.endswith("+00"): x += ":00"
    if "+" not in x[10:]: x += "+00:00"
    head, zone = x[:-6], x[-6:]
    if "." in head: head = head.split(".")[0]
    return dt.datetime.fromisoformat(head + zone).timestamp()


def family(tags):
    for name, labels in FAMILIES:
        if any(t in labels for t in tags): return name
    return "other"


def daily(token):
    for a in range(5):
        try:
            r = s.get(D + "/prices-history", params={"token_id": token, "interval": "max", "bucket_seconds": 86400}, timeout=40)
            if r.status_code == 200: return [(p["timestamp"], p["price"]) for p in r.json().get("data") or [] if p.get("resolution_seconds") == 86400]
        except Exception: pass
        time.sleep(1 + a)
    return None


rows = {}
for f in FILES:
    for l in open(f):
        r = json.loads(l)
        try: r["t0"], r["t1"] = ts(r["start"]), ts(r["closed"])
        except Exception: continue
        if r["volume"] >= MINV and r["t1"] - r["t0"] >= (DAY + 2) * 86400: rows[r["cond"]] = r
print(f"markets that lived {DAY + 2} days or more with ${MINV:,.0f} traded: {len(rows)}", flush=True)

cache = {}
path = OUT + "/prices.jsonl"
if os.path.exists(path):
    for l in open(path):
        d = json.loads(l); cache[d["cond"]] = d["daily"]
todo = [r for r in rows.values() if r["cond"] not in cache]
with open(path, "a") as out, ThreadPoolExecutor(12) as ex:
    for n, (r, h) in enumerate(zip(todo, ex.map(lambda r: daily(r["tokens"][0]), todo))):
        if h is not None: cache[r["cond"]] = h; out.write(json.dumps({"cond": r["cond"], "daily": h}) + "\n")
        if n % 2000 == 1999: print("prices", n + 1, "of", len(todo), flush=True)

obs = []   # (family, series, event, price at the cut, outcome, start, volume, tags, slug, markets in the event, fee rate)
for r in rows.values():
    cut = r["t0"] + DAY * 86400
    pts = [p for t, p in cache.get(r["cond"]) or [] if cut - 86400 <= t + 86400 <= cut]   # the day that ended inside the cut's last day
    if not pts or not 0 < pts[-1] < 1: continue
    obs.append((family(r["tags"]), r["series"] or "", r["event"], pts[-1], r["yes"], r["t0"], r["volume"], r["tags"], r["slug"], r["n_markets"], r["fee"] or 0))
print(f"with a price on day {DAY}: {len(obs)} markets in {len({o[2] for o in obs})} events", flush=True)


def line(sel):
    """mean of (outcome - price), clustered by event; halves by listing date."""
    by = collections.defaultdict(list)
    for o in sel: by[o[2]].append(o[4] - o[3])
    n, k = len(sel), len(by)
    if k < 2: return None
    m = sum(sum(v) for v in by.values()) / n
    se = math.sqrt(k / (k - 1) * sum((sum(v) - m * len(v)) ** 2 for v in by.values())) / n
    order = sorted(sel, key=lambda o: o[5]); h = len(order) // 2
    hm = [statistics.mean(o[4] - o[3] for o in part) if part else float("nan") for part in (order[:h], order[h:])]
    p = statistics.mean(o[3] for o in sel)
    side = "NO" if m < 0 else "YES"; cost = 1 - p if m < 0 else p
    return n, k, p, 100 * m, 100 * se, m / se if se else 0, 100 * hm[0], 100 * hm[1], side, abs(m) / cost


lines = [f"Price on day {DAY} after listing against the outcome. {len(obs)} markets, {len({o[2] for o in obs})} events, "
         f"listed {dt.datetime.fromtimestamp(min(o[5] for o in obs), dt.timezone.utc):%Y-%m-%d} to "
         f"{dt.datetime.fromtimestamp(max(o[5] for o in obs), dt.timezone.utc):%Y-%m-%d}, ${MINV:,.0f} or more traded.",
         "Columns: markets, events, mean price, outcome minus price (cents), its standard error clustered by event, t, the same in",
         "the earlier and later half, and the side that looked cheap with its return on a dollar before the spread and the fee.", ""]
head = f"{'family':20} {'band':11} {'mkts':>6} {'evts':>5} {'price':>6} {'gap c':>7} {'se':>5} {'t':>6} {'half1':>7} {'half2':>7}  side  ret"
fams = ["all"] + [f for f, _ in FAMILIES] + ["other"]
for fam in fams:
    sel_f = [o for o in obs if fam == "all" or o[0] == fam]
    if len(sel_f) < 30: continue
    lines.append(head)
    for lo, hi in BANDS:
        x = line([o for o in sel_f if lo <= o[3] < hi])
        if x and x[0] >= 20:
            lines.append(f"{fam:20} {lo:.2f}-{min(hi, 1):.2f}  {x[0]:6d} {x[1]:5d} {x[2]:6.3f} {x[3]:+7.2f} {x[4]:5.2f} {x[5]:+6.2f} {x[6]:+7.2f} {x[7]:+7.2f}  {x[8]:4} {x[9]:+.1%}")
    lines.append("")
# the series with the widest gaps: long shots (under 0.30) and favourites (0.70 and over), 40 markets or more in 8 events or more
lines.append("Series, long shots under 0.30 and favourites at 0.70 or more (40 markets and 8 events or more), by t")
found = []
for ser in {o[1] for o in obs if o[1]}:
    for name, lo, hi in (("under 0.30", 0, .30), ("0.70 and over", .70, 1.001)):
        x = line([o for o in obs if o[1] == ser and lo <= o[3] < hi])
        if x and x[0] >= 40 and x[1] >= 8: found.append((abs(x[5]), ser, name, x))
for _, ser, name, x in sorted(found, reverse=True)[:25]:
    lines.append(f"{ser[:34]:34} {name:13} {x[0]:6d} {x[1]:5d} {x[2]:6.3f} {x[3]:+7.2f} {x[4]:5.2f} {x[5]:+6.2f} {x[6]:+7.2f} {x[7]:+7.2f}  {x[8]:4} {x[9]:+.1%}")
# the same by tag: a tag is a finer family than the eleven above, and one market carries several
lines += ["", "Tags, the same two bands (60 markets and 12 events or more), by t. About 2 x the number of tags were looked at."]
found = []; tags = collections.Counter(t for o in obs for t in set(o[7]))
for tag in [t for t, n in tags.items() if n >= 60]:
    for name, lo, hi in (("under 0.30", 0, .30), ("0.70 and over", .70, 1.001)):
        x = line([o for o in obs if tag in o[7] and lo <= o[3] < hi])
        if x and x[0] >= 60 and x[1] >= 12: found.append((abs(x[5]), tag, name, x))
lines.append(f"({len(found)} tag and band pairs)")
for _, tag, name, x in sorted(found, reverse=True)[:30]:
    lines.append(f"{tag[:34]:34} {name:13} {x[0]:6d} {x[1]:5d} {x[2]:6.3f} {x[3]:+7.2f} {x[4]:5.2f} {x[5]:+6.2f} {x[6]:+7.2f} {x[7]:+7.2f}  {x[8]:4} {x[9]:+.1%}")
open(OUT + f"/calibration_day{DAY}.txt", "w").write("\n".join(lines) + "\n")
json.dump([list(o) for o in obs], open(OUT + f"/calibration_day{DAY}.json", "w"))
print("\n".join(lines))
