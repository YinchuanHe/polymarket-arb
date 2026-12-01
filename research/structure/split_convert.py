"""The split + convert idea, priced on live quotes.

In a NegRisk event $1 can be turned into one YES share of every outcome (split one market into YES + NO,
convert the NO into YES of all the others). Sell the outcomes that have a real bid, keep the rest.
The kept basket then costs 1 - (what the sold outcomes fetched after taker fees). It is only a bargain
if that is less than the kept outcomes are worth. Compare it with their own bids, midpoints and asks.
"""
import sys, json, statistics
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.api import Api
api = Api(pause=0.02)
rows = []; n_neg = 0
for ev in api.active_events():
    if not ev.get('negRisk'): continue
    ms = []
    for m in ev.get('markets') or []:
        if m.get('closed') or not m.get('active'): continue
        try: bid, ask = float(m.get('bestBid') or 0), float(m.get('bestAsk') or 1)
        except (TypeError, ValueError): continue
        rate = float((m.get('feeSchedule') or {}).get('rate') or 0) if m.get('feesEnabled') else 0.0
        ms.append((bid, ask, rate, float(m.get('volume24hr') or 0), m.get('groupItemTitle') or '', bool(m.get('acceptingOrders'))))
    if len(ms) < 3 or not all(x[5] for x in ms): continue
    n_neg += 1
    s_bid = sum(x[0] for x in ms); s_ask = sum(x[1] for x in ms)
    for cut in (0.05, 0.10):
        sold = [x for x in ms if x[0] >= cut]; kept = [x for x in ms if x[0] < cut]
        if not sold or not kept: continue
        got = sum(b - r * b * (1 - b) for b, a, r, *_ in sold)
        cost = 1 - got
        k_bid = sum(x[0] for x in kept); k_ask = sum(x[1] for x in kept)
        k_mid = sum((x[0] + min(x[1], x[0] + 0.05)) / 2 for x in kept)  # a missing or far ask is not a price
        rows.append(dict(slug=ev.get('slug', ''), cut=cut, n=len(ms), kept=len(kept), s_bid=s_bid, s_ask=s_ask, got=got, cost=cost,
                         k_bid=k_bid, k_mid=k_mid, k_ask=k_ask, vol=float(ev.get('volume24hr') or 0), aug=bool(ev.get('negRiskAugmented'))))
print('NegRisk events with 3+ open outcomes:', n_neg)
for cut in (0.05, 0.10):
    r = [x for x in rows if x['cut'] == cut]
    liq = [x for x in r if x['vol'] >= 10_000]
    for name, sel in (('all', r), ('24h volume >= $10k', liq)):
        if not sel: continue
        q = lambda key: statistics.median(x[key] for x in sel)
        print(f"\nSell every outcome bid at {cut:.2f}+, keep the rest - {name}: {len(sel)} events")
        print(f"  median: outcomes {q('n'):.0f}, kept {q('kept'):.0f}; sold fetch ${q('got'):.3f}; kept basket costs ${q('cost'):.3f}")
        print(f"          the same basket: bids ${q('k_bid'):.3f}, midpoints ${q('k_mid'):.3f}, asks ${q('k_ask'):.3f}")
        print(f"  basket cheaper than its own bids (pure arbitrage): {sum(x['cost'] < x['k_bid'] - 1e-9 for x in sel)} events")
        print(f"  cheaper than midpoints: {sum(x['cost'] < x['k_mid'] for x in sel)} ({100*sum(x['cost'] < x['k_mid'] for x in sel)/len(sel):.0f}%);  cheaper than asks: {sum(x['cost'] < x['k_ask'] for x in sel)} ({100*sum(x['cost'] < x['k_ask'] for x in sel)/len(sel):.0f}%)")
        print(f"  median (cost - midpoints): {statistics.median(x['cost'] - x['k_mid'] for x in sel):+.3f};  sum of all bids median {q('s_bid'):.3f}, sum of all asks {q('s_ask'):.3f}")
best = sorted([x for x in rows if x['cut'] == 0.05 and x['vol'] >= 10_000], key=lambda x: x['cost'] - x['k_mid'])[:12]
print('\nBest cases (cut 0.05, volume >= $10k): cost vs midpoints')
for x in best:
    print(f"  cost ${x['cost']:.3f} vs bids ${x['k_bid']:.3f} / mids ${x['k_mid']:.3f} / asks ${x['k_ask']:.3f}  kept {x['kept']}/{x['n']}  sum bids {x['s_bid']:.3f}  vol ${x['vol']:,.0f}  {x['slug'][:46]}")
json.dump(rows, open(sys.argv[1], 'w'))
