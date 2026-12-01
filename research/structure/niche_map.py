"""Niche map: every open market grouped into series, to see where thin competition meets real flow.

A series is the event slug with dates and numbers stripped ("highest-temperature-in-tokyo", "nba-#-#").
Per series: markets with a two-sided quote, 24h volume, resting liquidity, reward pool, typical spread.
'gross' = 24h volume x half the median spread: what all makers together could earn in a day before
adverse selection. gross and rewards are shown per dollar of resting liquidity (what a new maker competes with).
"""
import sys, json, re, statistics
from collections import defaultdict
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.api import Api
from pmarb.paper import category, reward_terms
api = Api(pause=0.02)
MONTH = r'(january|february|march|april|may|june|july|august|september|october|november|december)'
def series(slug):
    s = re.sub(MONTH + r'-\d+(-\d{4})?', '#', slug)
    s = re.sub(r'\d{4}-\d{2}-\d{2}', '#', s)
    s = re.sub(r'\d[\d,.]*[kmb]?', '#', s)
    return re.sub(r'(-#)+', '-#', s)[:60]
g = defaultdict(lambda: dict(n=0, vol=0.0, liq=0.0, rew=0.0, spreads=[], cats=defaultdict(int), tags=defaultdict(int), ex=''))
n_ev = 0
for ev in api.active_events():
    n_ev += 1
    key = series(ev.get('slug') or '')
    for m in ev.get('markets') or []:
        if not m.get('acceptingOrders') or m.get('closed'): continue
        try: bid, ask = float(m['bestBid']), float(m['bestAsk'])
        except (KeyError, TypeError, ValueError): continue
        if not 0 < bid < ask < 1: continue
        a = g[key]; a['n'] += 1; a['vol'] += float(m.get('volume24hr') or 0); a['liq'] += float(m.get('liquidityNum') or 0)
        a['rew'] += reward_terms(m)['reward_rate']; a['cats'][category(m)] += 1; a['ex'] = ev.get('slug', '')
        if 0.05 <= (bid + ask) / 2 <= 0.95: a['spreads'].append(ask - bid)
        for t in ev.get('tags') or []: a['tags'][t.get('slug') or ''] += 1
rows = []
for k, a in g.items():
    if a['n'] < 3 or not a['spreads'] or a['liq'] <= 0: continue
    sp = statistics.median(a['spreads'])
    rows.append(dict(series=k, n=a['n'], vol=a['vol'], liq=a['liq'], rew=a['rew'], spread=sp, gross=a['vol'] * sp / 2,
                     cat=max(a['cats'], key=a['cats'].get), ex=a['ex']))
json.dump(rows, open(sys.argv[1], 'w'))
print(f'events {n_ev}, series {len(rows)}; totals: 24h volume ${sum(r["vol"] for r in rows):,.0f}, rewards ${sum(r["rew"] for r in rows):,.0f}/day')
def show(title, key, flt):
    print(f'\n{title}')
    print(f"{'series':<44} {'cat':<12} {'mkts':>4} {'vol24h':>10} {'liquidity':>10} {'spread':>6} {'gross/day':>9} {'rewards':>8} {'(gross+rew)/liq':>15}")
    for r in sorted([r for r in rows if flt(r)], key=key, reverse=True)[:22]:
        print(f"{r['series'][:44]:<44} {r['cat'][:12]:<12} {r['n']:>4} {r['vol']:>10,.0f} {r['liq']:>10,.0f} {100*r['spread']:>5.1f}c {r['gross']:>9,.0f} {r['rew']:>8,.0f} {100*(r['gross']+r['rew'])/r['liq']:>14.1f}%")
niche = lambda r: 2_000 <= r['vol'] <= 300_000
show('NICHE SERIES ($2k-$300k a day) by maker revenue pool per dollar of resting liquidity', lambda r: (r['gross'] + r['rew']) / r['liq'], niche)
show('NICHE SERIES by reward pool', lambda r: r['rew'], niche)
show('NICHE SERIES by gross spread revenue', lambda r: r['gross'], niche)
by = defaultdict(lambda: [0, 0.0, 0.0, 0.0, 0.0])
for r in rows:
    a = by[r['cat']]; a[0] += r['n']; a[1] += r['vol']; a[2] += r['liq']; a[3] += r['rew']; a[4] += r['gross']
print('\nBY FEE CATEGORY'); print(f"{'category':<22} {'mkts':>6} {'vol24h':>12} {'liquidity':>12} {'rewards':>8} {'gross':>9} {'(gross+rew)/liq':>15}")
for c, a in sorted(by.items(), key=lambda kv: -(kv[1][3] + kv[1][4]) / max(kv[1][2], 1)):
    if a[0] >= 20: print(f"{c:<22} {a[0]:>6} {a[1]:>12,.0f} {a[2]:>12,.0f} {a[3]:>8,.0f} {a[4]:>9,.0f} {100*(a[3]+a[4])/max(a[2],1):>14.1f}%")
