"""Screens (ideas 75 to 78): four cuts of taker_bands.py's cells, each one a guess written before the table was read.
Usage: taker_band_cuts.py TAKER_BANDS.json     (the file taker_bands.py saved; nothing is fetched)

75  earnings markets: slugs or tags that name earnings, a beat or a quarter's figure
76  token launches: "FDV above ... one day after launch", market cap after launch, public sales, airdrops
77  deadlines: "... by <date>" and "before <year>" markets that are not games, crypto prices or weather; the guess is that
    the buyer of No near the end is paid for waiting
78  long shots in events of 10 outcomes or more, against events of 2 to 9 and single markets; the guess is that the buyer
    of a long shot overpays most where there are many names
For each cut and price paid: markets, events, dollars bought, gain after the fee, cents a share with a standard error
clustered by event, t, and the two halves by end date. The fills are taker buys from 72 to 24 hours before the scheduled end.

Then the same cells counted another way, because the two ways disagree: EQUAL SHARES IN EVERY MARKET. A market's fills in
a band are pooled into one number (gain a share), and the mean is taken over markets, clustered by event. Dollars follow
the few large markets; this follows the many small ones, which is where $1,000 would be spread. Printed by family, and
for four groups: numeric ladders outside crypto (tweet counts, shares and indices, economy, weather), crypto, deadline
markets, and everything else that is not a game."""
import sys, json, math, re, collections, statistics

d = json.load(open(sys.argv[1])); BANDS, cells = d["bands"], d["cells"]
# cell: family, tags, series, event, slug, end, outcomes in the event, band, shares, dollars, gain, fills
GROUPS = [(f"{lo:.2f}-{hi:.2f}", (i,)) for i, (lo, hi) in enumerate(BANDS)] + [("under 0.30", (0, 1, 2)), ("0.70-0.99", (5, 6, 7)), ("all", tuple(range(len(BANDS))))]


def line(sel):
    by = collections.defaultdict(lambda: [0.0, 0.0])
    for c in sel: by[c[3]][0] += c[10]; by[c[3]][1] += c[8]
    k = len(by); shares = sum(v[1] for v in by.values()); gain = sum(v[0] for v in by.values())
    if k < 3 or not shares: return None
    m = gain / shares; se = math.sqrt(k / (k - 1) * sum((v[0] - m * v[1]) ** 2 for v in by.values())) / shares
    order = sorted(sel, key=lambda c: c[5]); h = len(order) // 2
    hm = [100 * sum(c[10] for c in part) / max(sum(c[8] for c in part), 1e-9) for part in (order[:h], order[h:])]
    top = max(by.values(), key=lambda v: abs(v[0]))[0]
    return len({c[4] for c in sel}), k, sum(c[9] for c in sel), gain, 100 * m, 100 * se, m / se if se else 0, hm[0], hm[1], top


def table(name, sel):
    print(f"\n{name}: {len({c[4] for c in sel})} markets in {len({c[3] for c in sel})} events")
    print(f"{'paid':11} {'mkts':>6} {'evts':>5} {'bought $':>11} {'gain $':>10} {'c/share':>8} {'se':>5} {'t':>6} {'half1':>7} {'half2':>7} {'largest event $':>16}")
    for label, bs in GROUPS:
        x = line([c for c in sel if c[7] in bs])
        if x and x[0] >= 10:
            print(f"{label:11} {x[0]:6d} {x[1]:5d} {x[2]:11,.0f} {x[3]:+10,.0f} {x[4]:+8.2f} {x[5]:5.2f} {x[6]:+6.2f} {x[7]:+7.2f} {x[8]:+7.2f} {x[9]:+16,.0f}")


def has(c, pattern, tags=()):
    return bool(re.search(pattern, c[4] + " " + c[3])) or any(t in tags for t in c[1])


DEADLINE = r"-by-|-before-20\d\d|-before-(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|-in-20\d\d$"
table("75 earnings", [c for c in cells if has(c, r"earnings|-beat-|-eps-|quarterly", ("Earnings",))])
table("76 token launches", [c for c in cells if has(c, r"fdv|market-cap-.*after-launch|airdrop|-tge-|public-sale|launch-a-token", ("Token Launch", "Airdrops", "Pre-Market"))])
table("77 deadlines, not games, crypto prices or weather", [c for c in cells if re.search(DEADLINE, c[4]) and c[0] not in ("games", "crypto", "weather")])
quiet = [c for c in cells if c[0] != "games"]
table("78 not games, events of 10 outcomes or more", [c for c in quiet if c[6] >= 10])
table("78 not games, events of 2 to 9 outcomes", [c for c in quiet if 2 <= c[6] <= 9])
table("78 not games, single markets", [c for c in quiet if c[6] == 1])


def equal(sel):
    mk = collections.defaultdict(lambda: [0.0, 0.0, 0.0, None])
    for c in sel:
        m = mk[c[4]]; m[0] += c[8]; m[1] += c[9]; m[2] += c[10]; m[3] = (c[3], c[5])
    by = collections.defaultdict(list)
    for m in mk.values(): by[m[3][0]].append(m[2] / m[0])
    n, k = len(mk), len(by)
    if k < 5: return None
    mean = sum(sum(v) for v in by.values()) / n
    se = math.sqrt(k / (k - 1) * sum((sum(v) - mean * len(v)) ** 2 for v in by.values())) / n
    order = sorted(mk.values(), key=lambda m: m[3][1]); h = len(order) // 2
    hm = [100 * statistics.mean(m[2] / m[0] for m in part) for part in (order[:h], order[h:])]
    return n, k, statistics.mean(m[1] / m[0] for m in mk.values()), 100 * mean, 100 * se, mean / se if se else 0, hm[0], hm[1], statistics.median(m[1] for m in mk.values())


def equal_table(name, sel, groups=((0,), (1,), (2,), (1, 2), (5,), (6,), (7,), (6, 7))):
    rows = [(g, equal([c for c in sel if c[7] in g])) for g in groups]
    if not any(x and x[0] >= 30 for _, x in rows): return
    print(f"\n{name}")
    print(f"{'paid':11} {'mkts':>6} {'evts':>5} {'price':>6} {'c/share':>8} {'se':>5} {'t':>6} {'half1':>7} {'half2':>7} {'median $ a market':>18}")
    for g, x in rows:
        if x and x[0] >= 30:
            print(f"{BANDS[g[0]][0]:.2f}-{BANDS[g[-1]][1]:.2f}   {x[0]:6d} {x[1]:5d} {x[2]:6.3f} {x[3]:+8.2f} {x[4]:5.2f} {x[5]:+6.2f} {x[6]:+7.2f} {x[7]:+7.2f} {x[8]:18,.0f}")


print("\n\nEQUAL SHARES IN EVERY MARKET")
NUMERIC = ("tweet counts", "shares and indices", "economy", "weather")
equal_table("numeric ladders outside crypto (tweet counts, shares and indices, economy, weather)", [c for c in cells if c[0] in NUMERIC])
equal_table("crypto", [c for c in cells if c[0] == "crypto"])
equal_table("deadlines, not games, crypto prices or weather", [c for c in cells if re.search(DEADLINE, c[4]) and c[0] not in ("games", "crypto", "weather")])
equal_table("everything else that is not a game", [c for c in cells if c[0] not in NUMERIC + ("crypto", "games")])
for fam in sorted({c[0] for c in cells}):
    equal_table(fam, [c for c in cells if c[0] == fam])
