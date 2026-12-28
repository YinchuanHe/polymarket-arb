"""Screen (idea 83, after trials 48 and 49): what the maker at the FRONT of the queue made on the favourite's buyers, and
what is left of it one tick inside. Usage: front.py OUTDIR SETTLED.jsonl [...]   (reads rest.py's cached tapes in OUTDIR/full; no network)

Trial 48 rested one bid at the first signal's price and counted a fill only when the price traded through it: +0.76c a
share, and a loss in dollars. The census cell it came from is the maker of every taker buy. This prints that maker:
  front   every taker buy of the favourite at 0.85 <= p < 0.99 in the window fills a bid for the cheap side at 1 - p;
  inside  the same fills at 1 - p + one tick (0.1c when p is above 0.96, 1c otherwise): the price of standing in front.
  in100   trials 50 and 51 (PLAN_FRONT.txt): the inside fills, for 100 shares a market instead of $25.
Share for share until $25 is spent in a market (100 shares for in100). Gain a share: 1 or 0, less the cost; no fee. Two means, as in the screens:
by market (each market's own cents a share, averaged) and by dollars at the cap. Clusters: events. A screen on periods
already read: it is not a result, and a tape cannot show whether a bid one tick inside would have stayed in front."""
import sys, json, gzip, os, re, math, collections, statistics, datetime as dt

OUT, FILES = sys.argv[1], sys.argv[2:]; FROM, STAKE, SHARES = 72 * 3600, 25.0, 100.0
sys.argv = [sys.argv[0], OUT]                      # the helpers below are rest.py's
FAMILIES = [("mentions", ("Mentions",)), ("tweet counts", ("Tweet Markets",)), ("weather", ("Weather", "Temperature", "Daily Temperature")),
            ("games", ("Sports", "Esports", "Games")), ("crypto", ("Crypto", "Crypto Prices", "Bitcoin")),
            ("shares and indices", ("Stocks", "Equities", "Indices", "Earnings", "Finance")),
            ("economy", ("Economy", "Fed", "Fed Rates", "Economic Policy", "Business")), ("elections", ("Elections", "Global Elections", "US Election")),
            ("geopolitics", ("Geopolitics", "Middle East", "Ukraine", "World")), ("politics", ("Politics",)),
            ("tech and AI", ("Tech", "AI", "Science")), ("culture", ("Culture", "Pop Culture", "Movies", "Music", "Awards"))]
NUMERIC = ("tweet counts", "shares and indices", "economy", "weather")
DEADLINE = r"-by-|-before-20\d\d|-before-(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|-in-20\d\d$"
BANDS = [(0.85, 0.99), (0.85, 0.95), (0.95, 0.99)]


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
    if r["fam"] in NUMERIC: return "numeric"
    if r["fam"] == "crypto": return "crypto"
    if r["fam"] == "games": return "games"
    if re.search(DEADLINE, r["slug"]) and r["fam"] != "weather": return "deadline"
    return "the rest"


rows = {}
for f in FILES:
    for l in open(f):
        try: r = json.loads(l); r["t0"], r["t1"], r["te"] = ts(r["start"]), ts(r["closed"]), ts(r["end"])
        except Exception: continue
        if r["te"] - r["t0"] >= 4 * 86400 and r["t1"] >= r["te"] - FROM: r["fam"] = family(r["tags"]); r["grp"] = group(r); rows[r["cond"]] = r

recs = []      # one a market, band and rule: (group, family, event, end, band, rule, shares, cost $, won)
for r in rows.values():
    path = f"{OUT}/full/{r['cond']}.json.gz"
    if not os.path.exists(path): continue
    prints = json.load(gzip.open(path, "rt"))
    if not prints: continue
    prints = sorted((x for x in prints if x[3] in (0, 1) and x[4] == 1 and x[0] <= r["t1"] and 0.85 <= x[1] < 0.99), key=lambda x: x[0])
    if not prints: continue
    fav = prints[0][3]; won = 1.0 if (r["yes"] == 1.0) == (fav == 1) else 0.0
    for bi, (lo, hi) in enumerate(BANDS):
        for rule in ("front", "inside", "in100"):
            sh = usd = 0.0
            for t, p, size, idx, buy in prints:
                if idx != fav or not lo <= p < hi: continue
                c = 1 - p + (0 if rule == "front" else (0.001 if p > 0.96 else 0.01))
                take = min(size, SHARES - sh) if rule == "in100" else min(size, (STAKE - usd) / c)
                if take <= 0: break
                sh += take; usd += take * c
            if sh > 0: recs.append((r["grp"], r["fam"], r["event"], r["te"], bi, rule, sh, usd, won))


def line(sel):
    ev = collections.defaultdict(lambda: [0.0, 0, 0.0])
    for x in sel: v = ev[x[2]]; v[0] += x[8] - x[7] / x[6]; v[1] += 1; v[2] += x[6] * x[8] - x[7]
    k, n = len(ev), len(sel)
    if k < 8: return None
    q = sum(v[0] for v in ev.values()) / n; sq = math.sqrt(k / (k - 1) * sum((v[0] - q * v[1]) ** 2 for v in ev.values())) / n
    d = sum(v[2] for v in ev.values()) / n; sd = math.sqrt(k / (k - 1) * sum((v[2] - d * v[1]) ** 2 for v in ev.values())) / n
    order = sorted(sel, key=lambda x: x[3]); h = n // 2
    hm = [100 * statistics.mean(x[8] - x[7] / x[6] for x in part) for part in (order[:h], order[h:])]
    hd = [sum(x[6] * x[8] - x[7] for x in part) for part in (order[:h], order[h:])]
    return n, k, statistics.mean(x[7] / x[6] for x in sel), 100 * q, q / sq if sq else 0, hm, sum(x[8] for x in sel), sum(x[7] for x in sel), d * n, d / sd if sd else 0, hd


ends = [x[3] for x in recs]; months = max((max(ends) - min(ends)) / (30.44 * 86400), 1)
out = [f"The maker of the favourite's buyers, 72 to 24 hours before the end. End dates {dt.datetime.fromtimestamp(min(ends), dt.timezone.utc):%Y-%m-%d} to "
       f"{dt.datetime.fromtimestamp(max(ends), dt.timezone.utc):%Y-%m-%d}.", "",
       f"{'group':18} {'p':9} {'rule':6} {'mkts':>5} {'evts':>5} {'cost':>6} {'c/share':>8} {'t':>6} {'half1':>7} {'half2':>7} {'won':>5} {'mkts/mo':>8} {'staked $':>9} {'made $':>8} {'t of $':>6} {'half1 $':>8} {'half2 $':>8}"]
groups = ["numeric", "crypto", "deadline", "the rest"] + list(NUMERIC) + ["numeric, no weather"]     # the last row was added after trial 50: a cut made after the fact
for g in groups:
    for bi, (lo, hi) in enumerate(BANDS):
        if (g in NUMERIC or g == "numeric, no weather") and bi: continue
        for rule in ("front", "inside", "in100"):
            x = line([v for v in recs if (v[0] == g or v[1] == g or (g == "numeric, no weather" and v[0] == "numeric" and v[1] != "weather")) and v[4] == bi and v[5] == rule])
            if x: out.append(f"{g:18} {lo:.2f}-{hi:.2f} {rule:6} {x[0]:5d} {x[1]:5d} {x[2]:6.3f} {x[3]:+8.2f} {x[4]:+6.2f} {x[5][0]:+7.2f} {x[5][1]:+7.2f} {int(x[6]):5d} {x[0] / months:8.1f} "
                              f"{x[7]:9,.0f} {x[8]:+8,.0f} {x[9]:+6.2f} {x[10][0]:+8,.0f} {x[10][1]:+8,.0f}")
    out.append("")
out.append("THE BAR OF TRIALS 50 AND 51 (in100, 0.85-0.99): dollars a market")
for g in ("numeric", "crypto"):
    sel = [v for v in recs if v[0] == g and v[4] == 0 and v[5] == "in100"]; x = line(sel)
    if not x: continue
    out.append(f"{g}: {x[0]} markets in {x[1]} events, {x[0] / months:.1f} a month; cost of the fills ${x[7]:,.0f}; made ${x[8]:+,.0f} (t {x[9]:+.2f}); halves ${x[10][0]:+,.0f} and ${x[10][1]:+,.0f}; "
               f"{int(x[6])} won at a mean cost of {x[2]:.3f}")
    ev = collections.defaultdict(float)
    for v in sel: ev[v[2]] += v[6] * v[8] - v[7]
    top = max(ev.items(), key=lambda kv: abs(kv[1])); y = line([v for v in sel if v[2] != top[0]])
    out.append(f"{g}: without the largest event ({top[0][:40]}, ${top[1]:+,.0f}) ${y[8]:+,.0f} (t {y[9]:+.2f})")
    fam = collections.defaultdict(list)
    for v in sel: fam[v[1]].append(v[6] * v[8] - v[7])
    out.append(f"{g}: by family: " + "; ".join(f"{k} {len(v)} markets ${sum(v):+,.0f}" for k, v in sorted(fam.items(), key=lambda kv: -len(kv[1]))))
    for name, part in (("filled to 100 shares", [v for v in sel if v[6] > 99.99]), ("filled less", [v for v in sel if v[6] <= 99.99])):
        if part: out.append(f"{g}: {name}: {len(part)} markets, {100 * statistics.mean(v[8] for v in part):.1f}% won at a mean cost of {statistics.mean(v[7] / v[6] for v in part):.3f}, "
                            f"median {statistics.median(v[6] for v in part):.0f} shares, ${sum(v[6] * v[8] - v[7] for v in part):+,.0f}")
    byend = collections.defaultdict(float)
    for v in sel: byend[dt.datetime.fromtimestamp(v[3], dt.timezone.utc).strftime("%Y-%m")] += v[6] * v[8] - v[7]
    out.append(f"{g}: by month of the end date: " + "; ".join(f"{k} ${v:+,.0f}" for k, v in sorted(byend.items())))
open(OUT + "/front.txt", "w").write("\n".join(out) + "\n"); print("\n".join(out))
