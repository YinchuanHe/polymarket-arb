"""Screen (idea 89): can a follower use what the first hour's takers know about a new market?
Usage: first_follow.py OUTDIR      (no network: reads the markets and tapes first_hours.py cached in OUTDIR)

first_hours.py found that takers in a new market's first hour are ahead of the midpoint a day later. They are whoever
priced the new listing before its makers did; we cannot be them without their model. What a follower can do is read the
tape. The rule screened, in terms of a market's first outcome:
  lean     the net dollars takers put on it in the hour after the first trade (bought it or sold the other, less the
           reverse). Under $50 either way: no bet.
  entry    the first taker fill in the lean's direction from one to six hours after the first trade, at that fill's
           price: a price somebody did get, after the lean could be seen.
  mark     the hourly midpoint 24 hours after the entry. The taker's fee is not in it: at a rate of 0.05 it is up to
           1.25c a share, at 0.01 up to 0.25c.
Next to it, the first hour's own takers, marked the same way. Means by market, standard errors clustered by event."""
import sys, json, gzip, os, math, bisect, collections, statistics

OUT = sys.argv[1]; ms = json.load(open(OUT + "/markets.json"))


def mid_after(t, when):
    times = [x[0] for x in t["mids"]]; i = bisect.bisect_right(times, when + 24 * 3600) - 1
    return None if i < 0 or times[i] < when + 22 * 3600 else t["mids"][i][1]


def line(label, recs):
    if len(recs) < 8: print(f"  {label:44} {len(recs)} markets"); return
    by = collections.defaultdict(list)
    for e, g in recs: by[e].append(g)
    n, k = len(recs), len(by); m = sum(g for _, g in recs) / n
    se = math.sqrt(k / (k - 1) * sum((sum(v) - m * len(v)) ** 2 for v in by.values())) / n
    print(f"  {label:44} {n:5} markets {k:5} events  {100 * m:+6.2f}c a share (se {100 * se:.2f}, t {m / se:+.2f}), ahead in {100 * sum(g > 0 for _, g in recs) / n:.0f}%")


first, follow, used = collections.defaultdict(list), collections.defaultdict(list), 0
for m in ms:
    path = f"{OUT}/tape/{m['cond']}.json.gz"
    if not os.path.exists(path): continue
    t = json.load(gzip.open(path, "rt"))
    if not t: continue
    used += 1; t0 = t["first"]; fills = sorted(([w, (p if i == 0 else 1 - p), n, (1 if (i == 0) == bool(b) else -1), n * p] for w, p, n, i, b in t["fills"] if i in (0, 1)), key=lambda x: x[0])
    hour = [x for x in fills if x[0] < t0 + 3600]; net = sum(x[3] * x[4] for x in hour)
    if abs(net) < 50: continue
    d = 1 if net > 0 else -1; kind = "a leg of a many-outcome event" if m["neg_risk"] else "a market on its own"; size = "lean of $500 or more" if abs(net) >= 500 else "lean of $50 to $500"
    with_lean = [x for x in hour if x[3] == d]; shares = sum(x[2] for x in with_lean)
    marks = [(x, mid_after(t, x[0])) for x in with_lean]
    if shares and all(mk is not None for _, mk in marks):
        g = sum(x[2] * d * (mk - x[1]) for x, mk in marks) / shares
        for key in ("all", kind, size): first[key].append((m["event"], g))
    e = next((x for x in fills if t0 + 3600 <= x[0] < t0 + 6 * 3600 and x[3] == d), None)
    if e is None: continue
    mk = mid_after(t, e[0])
    if mk is None: continue
    g = d * (mk - e[1]); band = "entry at 0.10 to 0.90" if 0.10 <= e[1] <= 0.90 else "entry in the tails"
    for key in ("all", kind, size, band): follow[key].append((m["event"], g))
print(f"markets with a tape: {used}")
print("The first hour's takers on the side of the lean, to the midpoint a day later (fee not in)")
for key in first: line(key, first[key])
print("The follower: the next fill on that side one to six hours in, to the midpoint a day after it (fee not in)")
for key in follow: line(key, follow[key])
