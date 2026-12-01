"""Obscure markets, defined only by what was known when the trade happened.

A trade counts as 'in an obscure market' when the market had already been open for at least 7 days and
had traded less than a threshold in total up to that moment. Final volume is never used: it depends on
the outcome (surprises attract trading), which is how an earlier cut produced a false +15c edge.
In each market each (side, price bucket, obscurity tier) uses its first qualifying trade only.
Clusters are events; a second column leaves out everything that resolved in election week.
Election markets are shown apart: they are one correlated outcome, so their t-statistics are overstated.

Usage: analyze.py WORK
"""
import sys, json, math, re, time, calendar
from collections import defaultdict
W = sys.argv[1]
meta = {r['cid']: r for r in map(json.loads, open(f'{W}/markets.jsonl'))}
PROGRAMMATIC = ('weather', 'crypto', 'finance_prices')
ELECTORAL = re.compile(r'candidate-win|midterm|election|senate|governor|house-seats|primary|votes-cast|-win-the-|party-win|seats-in')
def kind(r):
    if r['sports']: return 'sports'
    if r['cat'].startswith(PROGRAMMATIC): return 'weather/prices'
    return 'ELECTIONS' if r['cat'] == 'politics_elections' or ELECTORAL.search(r['slug']) else 'EVENTS (no elections)'
BUCKETS = [(0.02, 0.10), (0.10, 0.30), (0.30, 0.50), (0.50, 0.70), (0.70, 0.90), (0.90, 0.98)]
TIERS = [('under $500 so far', 0, 500), ('$500-5k so far', 500, 5000), ('over $5k so far', 5000, 1e18)]
ELECTION = (calendar.timegm((2026, 11, 3, 0, 0, 0)), calendar.timegm((2026, 11, 9, 0, 0, 0)))
obs = []  # kind, tier, event, side, bucket, q, won, fee, election week?, usd of the trade, hours to close
for l in open(f'{W}/trades.jsonl'):
    j = json.loads(l); r = meta.get(j['cid'])
    if not r or not r.get('created'): continue
    born = calendar.timegm(time.strptime(r['created'], '%Y-%m-%dT%H:%M:%S'))
    cum = 0.0; seen = set()
    for ts, p, d, sh in sorted(j['trades']):
        q = p if d > 0 else 1 - p; usd = q * sh
        before, cum = cum, cum + usd
        if ts >= r['close'] or ts - born < 7 * 86400 or usd < 2: continue
        b = next((i for i, (lo, hi) in enumerate(BUCKETS) if lo <= q < hi), None)
        t = next(name for name, lo, hi in TIERS if lo <= before < hi)
        side = 'yes' if d > 0 else 'no'
        if b is None or (side, b, t) in seen: continue
        seen.add((side, b, t))
        won = r['yes_won'] if d > 0 else 1 - r['yes_won']
        obs.append((kind(r), t, r['event'], side, b, q, won, r['fee'] * q * (1 - q), ELECTION[0] <= r['close'] < ELECTION[1], usd, (r['close'] - ts) / 3600, r['cat']))
def cl(rows):
    ev = defaultdict(list)
    for e, v in rows: ev[e].append(v)
    per = [sum(v) / len(v) for v in ev.values()]; n = len(per)
    if n < 2: return n, float('nan'), float('nan')
    m = sum(per) / n
    return n, m, math.sqrt(sum((x - m) ** 2 for x in per) / (n - 1) / n)
print(f"qualifying first trades: {len(obs):,}")
for k in ('EVENTS (no elections)', 'ELECTIONS'):
    for tname, _, _ in TIERS:
        sel = [o for o in obs if o[0] == k and o[1] == tname]
        if len(sel) < 150: continue
        cats = {}
        for o in sel: cats[o[11]] = cats.get(o[11], 0) + 1
        print(f"\n{k}: market open 7+ days and traded {tname}   (median trade ${sorted(o[9] for o in sel)[len(sel)//2]:.0f}, median {sorted(o[10] for o in sel)[len(sel)//2]/24:.0f} days before close; {dict(sorted(cats.items(), key=lambda kv: -kv[1])[:5])})")
        print(f"  {'bought':<6} {'price':>11} {'events':>6} {'mkts':>5} {'avg px':>7} {'won':>6} {'edge c':>7} {'se':>5} {'t':>5} {'after fee %':>11} | without election week: edge c (se, events)")
        for side in ('yes', 'no'):
            for i, (lo, hi) in enumerate(BUCKETS):
                rows = [o for o in sel if o[3] == side and o[4] == i]
                if len(rows) < 25: continue
                n, m, se = cl([(o[2], o[6] - o[5]) for o in rows]); px = sum(o[5] for o in rows) / len(rows); fee = sum(o[7] for o in rows) / len(rows)
                rest = [o for o in rows if not o[8]]; n2, m2, se2 = cl([(o[2], o[6] - o[5]) for o in rest]) if len(rest) >= 10 else (0, float('nan'), float('nan'))
                print(f"  {side:<6} {lo:>5.2f}-{hi:<5.2f} {n:>6} {len(rows):>5} {px:>7.3f} {sum(o[6] for o in rows)/len(rows):>6.3f} {100*m:>+7.2f} {100*se:>5.2f} {m/se if se else 0:>+5.1f} {100*(m-fee)/px:>+11.1f} | {100*m2:>+6.1f} ({100*se2:.1f}, {n2})")

print("\nPooled over all prices 0.10-0.90 (one more cut, counted as a try): edge in cents per share, clustered by event")
for k in ('EVENTS (no elections)', 'ELECTIONS'):
    for tname, _, _ in TIERS:
        for side in ('yes', 'no'):
            rows = [o for o in obs if o[0] == k and o[1] == tname and o[3] == side and 1 <= o[4] <= 4]
            n, m, se = cl([(o[2], o[6] - o[5] - o[7]) for o in rows])
            rest = [o for o in rows if not o[8]]; n2, m2, se2 = cl([(o[2], o[6] - o[5] - o[7]) for o in rest])
            usd = sorted(o[9] for o in rows)
            print(f"  {k:<22} {tname:<18} bought {side:<3}: {100*m:>+6.2f} (se {100*se:.2f}, {n} events, {len(rows)} mkts) | without election week {100*m2:>+6.2f} (se {100*se2:.2f}, {n2}) | trade size median ${usd[len(usd)//2]:.0f}, 90th pct ${usd[int(len(usd)*.9)]:.0f}")
