"""Weather study, step 3: does a plain public forecast beat the market's day-ahead prices?

Model: tomorrow's high (low) = max (min) of the hourly forecast for the station's grid point, plus a
per-station correction and a normal error, both learned only from days that had already resolved.
Bucket probability = normal mass on [lo - 0.5, hi + 0.5) in the event's unit (whole-degree rounding per the rules).
Two decision times: 't12' noon local the day before (uses the forecast issued 48h ahead of each hour, which
was certainly published by then) and 't0' local midnight (uses the forecast issued 24h ahead of each hour).
Scores: log loss of market, model and a 50/50 blend; then a simple trading rule against the market price.
"""
import sys, json, math
from collections import defaultdict
S = sys.argv[1]
rows = json.load(open(f'{S}/events.json')); fc = json.load(open(f'{S}/forecasts.json')); px = json.load(open(f'{S}/prices.json'))
def cdf(x): return 0.5 * (1 + math.erf(x / math.sqrt(2)))
def point(r, key):
    f = fc.get(r['icao'])
    if not f: return None
    vals = [v for t, v in zip(f['time'], f[key]) if t.startswith(r['date']) and v is not None]
    if len(vals) < 20: return None
    c = max(vals) if r['kind'] == 'highest' else min(vals)
    return c * 9 / 5 + 32 if r['unit'] == 'F' else c
def centre(b):
    if b['lo'] < -900: return b['hi'] - 0.5
    if b['hi'] > 900: return b['lo'] + 0.5
    return (b['lo'] + b['hi']) / 2
def probs(r, mu, sd):
    out = []
    for b in r['buckets']:
        lo = -1e9 if b['lo'] < -900 else b['lo'] - 0.5
        hi = 1e9 if b['hi'] > 900 else b['hi'] + 0.5
        out.append(max(cdf((hi - mu) / sd) - cdf((lo - mu) / sd), 1e-4))
    s = sum(out); return [p / s for p in out]
dates = sorted({r['date'] for r in rows})
for when, key, lag in (('t12', 'd2', 2), ('t0', 'd1', 1)):
    res = []  # per event: (date, station, kind, market probs, model probs, winner, row)
    resid_all = []
    for r in rows:
        f = point(r, key)
        r['_f'] = f
        r['_res'] = None if f is None else centre(r['buckets'][r['winner']]) - f
    for r in rows:
        if r['_f'] is None: continue
        ps = [px.get(b['tok'], {}).get(when) for b in r['buckets']]
        if any(p is None for p in ps) or not 0.6 < sum(ps) < 1.4: continue
        cut = dates[max(0, dates.index(r['date']) - lag)]  # only days already resolved at decision time
        train = [x for x in rows if x['date'] < cut and x['kind'] == r['kind'] and x['unit'] == r['unit'] and x['_res'] is not None]
        if len(train) < 60: continue
        pooled = sum(x['_res'] for x in train) / len(train)
        own = [x['_res'] for x in train if x['icao'] == r['icao']]
        bias = (sum(own) + 3 * pooled) / (len(own) + 3)
        by = defaultdict(list)
        for x in train: by[x['icao']].append(x['_res'])
        dev = [v - (sum(vs) + 3 * pooled) / (len(vs) + 3) for vs in by.values() for v in vs]
        sd = max(math.sqrt(sum(d * d for d in dev) / len(dev)), 0.6)
        mk = [p / sum(ps) for p in ps]
        res.append((r['date'], r['icao'], r['kind'], mk, probs(r, r['_f'] + bias, sd), r['winner'], r, ps, sd))
    if not res: print(when, 'no events'); continue
    n = len(res)
    ll = lambda sel: -sum(math.log(max(p[w], 1e-4)) for p, w in sel) / len(sel)
    mk_ll = ll([(x[3], x[5]) for x in res]); md_ll = ll([(x[4], x[5]) for x in res])
    bl_ll = ll([([0.5 * a + 0.5 * b for a, b in zip(x[3], x[4])], x[5]) for x in res])
    top = lambda i: sum(1 for x in res if max(range(len(x[i])), key=lambda k: x[i][k]) == x[5]) / n
    print(f"\n=== decision time {when}: {n} events, {len({x[1] for x in res})} stations, {res[0][0] if res else ''}..{max(x[0] for x in res)}, error sd ~{sum(x[8] for x in res)/n:.2f} deg")
    print(f"log loss  market {mk_ll:.3f}   model {md_ll:.3f}   50/50 blend {bl_ll:.3f}   (lower is better)")
    print(f"top pick right  market {100*top(3):.1f}%   model {100*top(4):.1f}%;  avg market price of winner {sum(x[3][x[5]] for x in res)/n:.3f}, model {sum(x[4][x[5]] for x in res)/n:.3f}")
    for kind in ('highest', 'lowest'):
        sel = [x for x in res if x[2] == kind]
        if sel: print(f"  {kind}: n {len(sel)}  market {ll([(x[3], x[5]) for x in sel]):.3f}  model {ll([(x[4], x[5]) for x in sel]):.3f}")
    print("trading rule: buy a bucket when model probability exceeds its cost by the threshold; cost = raw price + 1c + fee; $1 per trade")
    for use, name in ((4, 'model'), ('blend', 'blend')):
        for th in (0.03, 0.06, 0.10, 0.15):
            pnl = defaultdict(float); stake = defaultdict(float); trades = 0
            for x in res:
                for i, b in enumerate(x[6]['buckets']):
                    raw = x[7][i]; pm = x[4][i] if use == 4 else 0.5 * x[4][i] + 0.5 * x[3][i]
                    cost = raw + 0.01 + b['fee'] * raw * (1 - raw)
                    if 0.02 <= raw <= 0.95 and pm - cost > th:
                        k = (x[0], x[1], x[2]); trades += 1
                        stake[k] += 1.0; pnl[k] += ((1.0 if i == x[5] else 0.0) - cost) / cost
            if trades < 20: continue
            per = [pnl[k] / stake[k] for k in stake]; m = sum(per) / len(per)
            se = math.sqrt(sum((v - m) ** 2 for v in per) / (len(per) - 1) / len(per))
            byday = defaultdict(list)
            for k in stake: byday[k[0]].append(pnl[k] / stake[k])
            dm = [sum(v) / len(v) for v in byday.values()]
            print(f"  {name:<5} threshold {th:.2f}: trades {trades:>5} in {len(stake):>4} events  return per $ {100*sum(pnl.values())/trades:+7.1f}%  per-event mean {100*m:+7.1f}% (se {100*se:.1f})  days positive {sum(d > 0 for d in dm)}/{len(dm)}")
