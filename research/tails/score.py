"""Trials 46 and 47 (PLAN.txt): the plan's one cell for each group, from the bets follow.py saved.
Usage: score.py BETS.json     (follow.py's OUTDIR/bets.json; nothing is fetched)

The cell is follow.py's band 0.05-0.30: the signal is the first taker buy of a side at 0.05 up to 0.30, the bet the next
one at least 600 seconds later at a price no higher. Prints the five lines of the bar for the numeric group (trial 46)
and the crypto group (trial 47)."""
import sys, json, math, collections, statistics, datetime as dt

bets = json.load(open(sys.argv[1]))   # groups, band, event, market, end, price, gain a share, fill dollars, family, slug


def line(sel, extra=0.0):
    by = collections.defaultdict(list)
    for x in sel: by[x[2]].append(x[6] - extra)
    n, k = len(sel), len(by)
    if k < 5: return (float("nan"),) * 3
    m = sum(sum(v) for v in by.values()) / n
    se = math.sqrt(k / (k - 1) * sum((sum(v) - m * len(v)) ** 2 for v in by.values())) / n
    return 100 * m, 100 * se, (m / se if se else 0)


for trial, group in ((46, "numeric"), (47, "crypto")):
    for _ in (0,):
        sel = [x for x in bets if group in x[0] and x[1] == 3]
        if not sel: print(f"trial {trial} ({group}): no bets"); continue
        m, se, t = line(sel); order = sorted(sel, key=lambda v: v[4]); h = len(order) // 2
        hm = [100 * statistics.mean(v[6] for v in part) for part in (order[:h], order[h:])]
        m1, _, t1 = line(sel, 0.01)
        ev = collections.defaultdict(float)
        for v in sel: ev[v[2]] += v[6]
        top = max(ev, key=lambda k: abs(ev[k])); mx, _, tx = line([v for v in sel if v[2] != top])
        fam = collections.defaultdict(list)
        for v in sel: fam[v[8]].append(v[6])
        months = max((max(v[4] for v in sel) - min(v[4] for v in sel)) / (30.44 * 86400), 1e-9)
        print(f"\nTRIAL {trial}, the {group} group, signal at 0.05 to 0.30: "
              f"{len(sel)} bets in {len({v[3] for v in sel})} markets and {len(ev)} events, end dates "
              f"{dt.datetime.fromtimestamp(min(v[4] for v in sel), dt.timezone.utc):%Y-%m-%d} to {dt.datetime.fromtimestamp(max(v[4] for v in sel), dt.timezone.utc):%Y-%m-%d}")
        print(f"  mean price paid {statistics.mean(v[5] for v in sel):.3f}; {sum(v[6] > 0 for v in sel)} won")
        print(f"  1. {m:+.2f}c a share, se {se:.2f}, t {t:+.2f}            {'meets' if m > 0 and t >= 3 else 'fails'}")
        print(f"  2. halves {hm[0]:+.2f}c and {hm[1]:+.2f}c                 {'meets' if min(hm) > 0 else 'fails'}")
        print(f"  3. with 1c added {m1:+.2f}c, t {t1:+.2f}                  {'meets' if m1 > 0 and t1 >= 2 else 'fails'}")
        above = [k for k, v in fam.items() if statistics.mean(v) > 0]
        print(f"  4. without the largest event ({top[:40]}) {mx:+.2f}c, t {tx:+.2f}; families: " +
              "; ".join(f"{k} {len(v)} bets {100 * statistics.mean(v):+.2f}c" for k, v in sorted(fam.items(), key=lambda kv: -len(kv[1]))) +
              f"    {'meets' if mx > 0 and (trial == 47 or len(above) >= 2) else 'fails'}")
        print(f"  5. {len(sel) / months:.0f} bets a month; median fill followed ${statistics.median(v[7] for v in sel):.0f}; "
              f"at $25 or the fill's dollars if smaller: ${sum(min(25.0, v[7]) / v[5] * v[6] for v in sel):+,.0f} in {months:.1f} months    "
              f"{'meets' if len(sel) / months >= 20 else 'fails'}")
