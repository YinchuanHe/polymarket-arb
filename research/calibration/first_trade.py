"""Buying the favourite, measured without look-ahead.

Rule: in each market, act on the FIRST trade whose favourite-side price falls in a bucket, and hold to
resolution. Two roles: 'take' = the taker bought the favourite at that price (we would pay the same ask);
'make' = the taker sold the favourite at that price (a resting bid of ours would have been filled there).
One entry per market, role and bucket. Markets of one game or event form one cluster for the standard error.
Markets: resolved in the last 28 days, volume >= $2,000, random 90 a day. Prices are executed prices.
"""
import sys, json, math, re
from collections import defaultdict
meta = {}
for l in open(sys.argv[1]):
    if l.strip():
        r = json.loads(l); meta[r['cid']] = r
BUCKETS = [(0.50, 0.70), (0.70, 0.90), (0.90, 0.95), (0.95, 0.98), (0.98, 0.99), (0.99, 0.995), (0.995, 0.9995)]
GAME = re.compile(r'^(.*-\d{4}-\d{2}-\d{2})')
def cluster(r):
    m = GAME.match(r['slug'])
    return m.group(1) if m and r['cat'].startswith('sports') else str(r['event'])
min_usd = float(sys.argv[3]) if len(sys.argv) > 3 else 0.0
entries = []  # (role, bucket, cluster, price, won, fee, hours, sports?)
for l in open(sys.argv[2]):
    if not l.strip(): continue
    t = json.loads(l); r = meta.get(t['cid'])
    if not r: continue
    seen = set()
    for ts, p, d, sh in sorted(t['trades']):
        if ts > r['close']: continue
        f = max(p, 1 - p); fav_is_yes = p >= 0.5
        if f * sh < min_usd: continue
        role = 'take' if (d > 0) == fav_is_yes else 'make'
        b = next((i for i, (lo, hi) in enumerate(BUCKETS) if lo <= f < hi), None)
        if b is None or (role, b) in seen: continue
        seen.add((role, b))
        won = 1.0 if (r['yes_won'] == 1.0) == fav_is_yes else 0.0
        fee = r['fee_rate'] * (f * (1 - f)) ** r['fee_exp'] if role == 'take' else 0.0
        entries.append((role, b, cluster(r), f, won, fee, (r['close'] - ts) / 3600, r['cat'].startswith('sports')))
def table(sel, title):
    print(f"\n{title}")
    print(f"{'role':>5} {'fav price':>13} {'clusters':>8} {'mkts':>5} {'losses':>6} {'avg px':>7} {'won':>6} {'edge c':>7} {'se':>5} {'t':>5} {'fee c':>6} {'net % of stake':>14} {'median hrs':>10}")
    for role in ('take', 'make'):
        for i, (lo, hi) in enumerate(BUCKETS):
            xs = [e for e in sel if e[0] == role and e[1] == i]
            cl = defaultdict(list)
            for e in xs: cl[e[2]].append(e)
            if len(cl) < 20: continue
            per = [(sum(e[3] for e in v) / len(v), sum(e[4] for e in v) / len(v), sum(e[5] for e in v) / len(v)) for v in cl.values()]
            n = len(per); px = sum(x[0] for x in per) / n; won = sum(x[1] for x in per) / n; fee = sum(x[2] for x in per) / n
            edges = [x[1] - x[0] for x in per]; edge = sum(edges) / n
            se = math.sqrt(sum((v - edge) ** 2 for v in edges) / (n - 1) / n)
            hrs = sorted(e[6] for e in xs)[len(xs) // 2]
            print(f"{role:>5} {lo:>6.3f}-{hi:<6.3f} {n:>8} {len(xs):>5} {sum(1 for e in xs if e[4] == 0):>6} {px:>7.4f} {won:>6.3f} {100*edge:>+7.2f} {100*se:>5.2f} {edge/se if se else 0:>+5.1f} {100*fee:>6.2f} {100*(edge-fee)/px:>+14.2f} {hrs:>10.1f}")
print(f"entries {len(entries):,} from {len(meta)} markets; minimum trade size ${min_usd:.0f}")
table(entries, 'ALL MARKETS')
table([e for e in entries if e[7]], 'SPORTS')
table([e for e in entries if not e[7]], 'NOT SPORTS')
