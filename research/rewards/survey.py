"""Sample the liquidity-reward opportunity across all rewarded markets over time.

Every few minutes: order books of every rewarded market among the 2,100 most traded, and for each the
reward a minimum-size two-sided quote would be estimated to earn, placed (a) at the best prices and
(b) further back, 60% of the way to the edge of the scoring range. Competitors are credited with the
average of the book's two sides (the most they can be getting). One JSON line per market per round.
"""
import sys, json, time
from datetime import datetime, timezone, timedelta
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.api import Api, token_ids
from pmarb.paper import category, _when, reward_terms
out, rounds, gap = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
api = Api()
ms = [m for m in api.top_markets(2100) if token_ids(m) and m.get('acceptingOrders') and reward_terms(m)['reward_rate'] > 0]
meta = {}
for m in ms:
    t = reward_terms(m)
    try:
        end = _when(m['endDate'])
        if m.get('gameStartTime'): end = min(end, _when(m['gameStartTime']))
    except Exception:
        continue
    meta[token_ids(m)[0]] = dict(slug=m['slug'], cat=category(m), vol=float(m.get('volume24hr') or 0), end=end.timestamp(),
                                 tick=float(m.get('orderPriceMinTickSize') or 0.01), start=(m.get('clobRewards') or [{}])[0].get('startDate'), **t)
print('rewarded markets', len(meta), 'pool $/day', round(sum(v['reward_rate'] for v in meta.values())), flush=True)
with open(out, 'a') as f:
    for k in range(rounds):
        t0 = time.time(); now = int(t0)
        try:
            books = api.books(list(meta))
        except Exception as e:
            print('round failed', str(e)[:80], flush=True); time.sleep(gap); continue
        for tok, m in meta.items():
            ob = books.get(tok)
            if not ob or not ob['bids'] or not ob['asks']: continue
            bid, ask = ob['bids'][0][0], ob['asks'][0][0]; mid = (bid + ask) / 2; v = m['reward_spread']; n = max(m['reward_min_size'], 1.0)
            def score(px, sz):
                room = v - abs(px - mid)
                return (room / v) ** 2 * sz if room > 1e-9 else 0.0
            others = (sum(score(p, s) for p, s in ob['bids']) + sum(score(p, s) for p, s in ob['asks'])) / 2
            row = dict(ts=now, tok=tok, mid=round(mid, 4), spread=round(ask - bid, 4), others=round(others, 1))
            for name, dist in (('best', (ask - bid) / 2), ('back', 0.6 * v)):
                mine = score(mid - dist, n)  # symmetric quote, so both sides score the same
                if not 0.10 <= mid <= 0.90 or mine <= 0:
                    row[name] = 0.0 if mine <= 0 else round(m['reward_rate'] * mine / (mine + others), 4)
                else:
                    row[name] = round(m['reward_rate'] * mine / (mine + others), 4)
            row['capital'] = round(n * (mid - (ask - bid) / 2) + n * (1 - mid - (ask - bid) / 2), 2)
            f.write(json.dumps(row) + '\n')
        f.flush()
        print(f'round {k + 1}/{rounds} at {datetime.fromtimestamp(now, timezone.utc):%H:%M:%S}', flush=True)
        if k + 1 < rounds: time.sleep(max(0, gap - (time.time() - t0)))
json.dump(meta, open(out + '.meta.json', 'w'))
