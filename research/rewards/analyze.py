"""Reward survey: what would $1,000 of minimum-size two-sided quotes be estimated to earn, and does it last?"""
import sys, json, time, statistics
from collections import defaultdict
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
meta = json.load(open(sys.argv[2]))
rounds = sorted({r['ts'] for r in rows}); now = rounds[-1]
by = defaultdict(dict)
for r in rows: by[r['tok']][r['ts']] = r
print(f"rounds {len(rounds)} over {(rounds[-1]-rounds[0])/60:.0f} min, markets {len(by)}")
cands = []
for tok, rs in by.items():
    m = meta.get(tok)
    if not m or len(rs) < len(rounds) * 0.8: continue
    first = rs.get(rounds[0])
    if not first: continue
    mids = [r['mid'] for r in rs.values()]
    if not all(0.10 <= x <= 0.90 for x in mids) or m['end'] - now < 86400: continue
    cap = statistics.mean(r['capital'] for r in rs.values())
    if cap <= 0 or cap > 150: continue
    cands.append(dict(tok=tok, m=m, cap=cap, rs=rs, move=max(mids) - min(mids),
                      best=statistics.mean(r['best'] for r in rs.values()), back=statistics.mean(r['back'] for r in rs.values()),
                      best0=first['best'], back0=first['back']))
print(f"eligible (mid 0.10-0.90 throughout, >24h to end, <=$150 per quote pair): {len(cands)} markets, pools ${sum(c['m']['reward_rate'] for c in cands):,.0f}/day")
def portfolio(key, excl=(), budget=1000.0):
    pick, cap = [], 0.0
    for c in sorted([c for c in cands if c['m']['cat'] not in excl], key=lambda c: -c[key] / c['cap']):
        if cap + c['cap'] > budget: continue
        pick.append(c); cap += c['cap']
    return pick, cap
for place, k0, k in (('at the best prices', 'best0', 'best'), ('further back (60% of the way to the edge)', 'back0', 'back')):
    for excl, name in (((), 'all categories'), (('weather', 'tech', 'zero', 'mentions'), 'excluding weather/tech/zero-fee/mentions')):
        pick, cap = portfolio(k0, excl)  # chosen on the first round only, then followed
        path = [sum(c['rs'][t][k] for c in pick if t in c['rs']) for t in rounds]
        print(f"\nQuotes {place}, {name}: {len(pick)} markets chosen at the first sample, capital ${cap:.0f}")
        print(f"  estimated $/day at each sample: " + ' '.join(f"{x:.0f}" for x in path))
        print(f"  first {path[0]:.0f}, average over the period {statistics.mean(path):.1f}, last {path[-1]:.0f}; markets whose mid moved 2c+ in the period: {sum(c['move'] >= 0.02 for c in pick)}")
        cats = defaultdict(float)
        for c in pick: cats[c['m']['cat']] += c[k]
        print("  by category: " + ', '.join(f"{a} ${b:.0f}" for a, b in sorted(cats.items(), key=lambda kv: -kv[1])[:6]))
print("\nPer-market yield (average over the period, quotes further back), all eligible markets:")
ys = sorted(c['back'] / c['cap'] for c in cands)
print("  percentiles of $/day per $ of capital: " + ', '.join(f"p{int(q*100)} {100*ys[int(q*(len(ys)-1))]:.2f}%" for q in (0.1, 0.25, 0.5, 0.75, 0.9, 0.97)))
cat = defaultdict(list)
for c in cands: cat[c['m']['cat']].append(c['back'] / c['cap'])
print("  median by category: " + ', '.join(f"{a} {100*statistics.median(v):.2f}% (n={len(v)})" for a, v in sorted(cat.items(), key=lambda kv: -statistics.median(kv[1])) if len(v) >= 8))
print("\nTop 15 by average yield, quotes further back:")
for c in sorted(cands, key=lambda c: -c['back'] / c['cap'])[:15]:
    print(f"  {100*c['back']/c['cap']:6.1f}%/day  est ${c['back']:6.2f} (first sample ${c['back0']:6.2f})  capital ${c['cap']:4.0f}  pool ${c['m']['reward_rate']:5.0f}  vol24 ${c['m']['vol']:>8,.0f}  moved {100*c['move']:.1f}c  [{c['m']['cat']}] {c['m']['slug'][:40]}")
