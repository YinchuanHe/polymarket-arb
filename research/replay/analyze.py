"""What do the paper trader's fills cost, measured on real historical books?

P&L of a fill = (midpoint N minutes later - fill price) in our favour, before any reward. Pooled over fills,
share-weighted, with a market-clustered bootstrap for the error. 'per market-day' divides by the hours the
strategy actually had quotes out. Only markets more than 24 hours from resolution or kick-off for the whole
block count as eligible, as in the live selection rules.
"""
import sys, json, glob, random, math
from collections import defaultdict
from datetime import datetime, timezone
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.paper import _when
meta = json.load(open('meta.json'))
rows = []
for f in sorted(glob.glob('sim/*.jsonl')):
    block = f.split('/')[-1][:-6]
    b_end = datetime.strptime(block, '%Y-%m-%dT%H').replace(tzinfo=timezone.utc).timestamp() + 7 * 3600
    for l in open(f):
        r = json.loads(l); m = meta.get(r['market'])
        if not m: continue
        try:
            ev = _when(m['end']).timestamp()
            if m.get('game'): ev = min(ev, _when(m['game']).timestamp())
        except Exception:
            continue
        r['block'] = block; r['m'] = m; r['lead_h'] = (ev - b_end) / 3600
        r['usd_h'] = r['usd'] / max(r['hours'], 0.1)
        rows.append(r)
print(f"markets replayed {len(rows)}; more than 24h from resolution/kick-off: {sum(r['lead_h'] >= 24 for r in rows)}; closer: {sum(r['lead_h'] < 24 for r in rows)}")
STR = ['spread', 'join', 'inside', 'thinq', 'farm_1.0c', 'farm_2.0c', 'farm_2.7c', 'farm_4.0c']
FARMS = STR[4:]
def stats(sel, strat, key='m10'):
    per = []  # per market: (pnl, usd, shares, fills, quoted hours)
    for r in sel:
        fs = [x for x in r['fills'] if x['strat'] == strat and x[key] is not None]
        per.append((sum(x[key] * x['shares'] for x in fs), sum(x['price'] * x['shares'] for x in fs), sum(x['shares'] for x in fs), len(fs), r['quoted'][strat]))
    tot = [sum(p[i] for p in per) for i in range(5)]
    if tot[1] <= 0: return None
    rng = random.Random(1); boots = []
    for _ in range(300):
        s = [per[rng.randrange(len(per))] for _ in per]
        u = sum(p[1] for p in s)
        if u > 0: boots.append(sum(p[0] for p in s) / u)
    mean = tot[0] / tot[1]; se = (sum((b - sum(boots) / len(boots)) ** 2 for b in boots) / max(len(boots) - 1, 1)) ** 0.5
    days = tot[4] / 24
    return dict(n=len(per), fills=tot[3], usd=tot[1], pct=100 * mean, se=100 * se, cents=100 * tot[0] / tot[2], days=days,
                usd_day=tot[1] / days if days else 0, pnl_day=tot[0] / days if days else 0)
def table(sel, title, strats=STR):
    print(f"\n{title}  ({len(sel)} markets)")
    print(f"{'strategy':<10} {'fills':>6} {'$ filled':>9} {'mkt-days':>8} {'$/mkt-day':>9} | {'1 min %':>8} {'10 min %':>9} {'(se)':>6} {'60 min %':>9} {'(se)':>6} | {'c/share 60m':>11} {'P&L per mkt-day':>15}")
    for s in strats:
        a, b, c = stats(sel, s, 'm1'), stats(sel, s, 'm10'), stats(sel, s, 'm60')
        if not b or not c: continue
        print(f"{s:<10} {b['fills']:>6} {b['usd']:>9,.0f} {b['days']:>8.1f} {b['usd_day']:>9.1f} | {a['pct']:>+8.2f} {b['pct']:>+9.2f} {b['se']:>6.2f} {c['pct']:>+9.2f} {c['se']:>6.2f} | {c['cents']:>+11.2f} {b['usd_day'] * c['pct'] / 100:>+15.2f}")
elig = [r for r in rows if r['lead_h'] >= 24]
spread_ok = [r for r in elig if r['m']['cat'] not in ('zero', 'tech', 'weather')]
table(spread_ok, 'SPREAD STRATEGY UNIVERSE: >24h out, excluding zero-fee/tech/weather', ['spread', 'join', 'inside', 'thinq'])
table(elig, 'ALL MARKETS >24h out')
table([r for r in rows if r['lead_h'] < 24], 'FOR CONTRAST: within 24h of resolution or kick-off (the rules exclude these)')
rw = [r for r in elig if r['m']['reward_spread'] > 0]
table(rw, 'FARM UNIVERSE: >24h out and with a reward programme', FARMS)
us = sorted(r['usd_h'] for r in rw)
t1, t2 = us[len(us) // 3], us[2 * len(us) // 3]
table([r for r in rw if r['usd_h'] <= t1], f'  farm universe, least traded third (<= ${t1:.0f}/hour)', FARMS)
table([r for r in rw if t1 < r['usd_h'] <= t2], f'  farm universe, middle third', FARMS)
table([r for r in rw if r['usd_h'] > t2], f'  farm universe, most traded third (> ${t2:.0f}/hour)', FARMS)
for cat in ('weather', 'sports', 'politics', 'no_fee', 'crypto', 'finance_prices', 'culture'):
    sel = [r for r in rw if r['m']['cat'] == cat]
    if len(sel) >= 25: table(sel, f'  farm universe, {cat}', ['farm_2.0c', 'farm_2.7c', 'farm_4.0c'])
print('\nSTABILITY: spread strategy 60-minute result by block (its own universe)')
for b in sorted({r['block'] for r in rows}):
    s = stats([r for r in spread_ok if r['block'] == b], 'spread', 'm60'); f = stats([r for r in rw if r['block'] == b], 'farm_2.7c', 'm60')
    print(f"  {b}: spread {s['pct']:+.2f}% on ${s['usd']:,.0f} ({s['n']} mkts) | farm 2.7c {f['pct']:+.2f}% on ${f['usd']:,.0f} ({f['n']} mkts)")
