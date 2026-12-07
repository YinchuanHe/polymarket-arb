"""Trial 21: the options rule on Solana and XRP targets, on executed prices. Rule and pass mark: ALTS_PLAN.txt.
Usage: alts_backtest.py WORKDIR   (after alts_collect.py)"""
import sys, json, math, bisect
from collections import defaultdict
import numpy as np
W = sys.argv[1]; PRODUCT = {'solana': 'SOL-USD', 'xrp': 'XRP-USD'}; THRESHOLD = 0.05; YEAR = 365 * 86400
rows = {r['cid']: r for r in map(json.loads, open(f'{W}/markets.jsonl'))}
dvol = json.load(open(f'{W}/dvol_eth.json')); dt_ = [r[0] + 3600 for r in dvol]; dv = [r[1] / 100 for r in dvol]   # an hourly bar is usable once it has closed
def hourly(product):
    h = json.load(open(f'{W}/{product}_hour.json')); t = np.array([r[0] + 3600 for r in h]); c = np.array([r[1] for r in h], float)
    return t[1:], np.diff(np.log(c)) ** 2
et, e2 = hourly('ETH-USD')
def ratio_series(product):
    """Coin's realised volatility over the trailing 720 hours divided by ETH's, at each completed hour."""
    ct, c2 = hourly(product); common = np.intersect1d(ct, et); a = c2[np.isin(ct, common)]; b = e2[np.isin(et, common)]
    ca, cb = np.concatenate([[0], np.cumsum(a)]), np.concatenate([[0], np.cumsum(b)])
    out_t, out_r = [], []
    for i in range(720, len(common)):
        out_t.append(int(common[i - 1])); out_r.append(math.sqrt((ca[i] - ca[i - 720]) / (cb[i] - cb[i - 720])))
    return out_t, out_r
N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
def fair(r, s, sig, tau):
    v = sig * math.sqrt(tau)
    if r['dir'] == 'above': return N((math.log(s / r['k']) - v * v / 2) / v)
    if r['dir'] == 'up':
        b = math.log(r['k'] / s)
        return 1.0 if b <= 0 else N((-b - v * v / 2) / v) + (s / r['k']) * N((-b + v * v / 2) / v)
    a = math.log(s / r['k'])
    return 1.0 if a <= 0 else N((-a + v * v / 2) / v) + (s / r['k']) * N((-a - v * v / 2) / v)
T, skipped, ratios = [], defaultdict(int), {}
trades = {j['cid']: j['trades'] for j in map(json.loads, open(f'{W}/trades.jsonl'))}
for coin, product in PRODUCT.items():
    bm = json.load(open(f'{W}/{product}_min.json'))
    mt = np.array([r[0] + 60 for r in bm]); mlo = np.array([r[1] for r in bm]); mhi = np.array([r[2] for r in bm]); mcl = np.array([r[3] for r in bm])
    rt, rr = ratio_series(product); ratios[coin] = (min(rr), sorted(rr)[len(rr) // 2], max(rr))
    for cid, r in rows.items():
        if r['coin'] != coin or not trades.get(cid): continue
        i0 = int(np.searchsorted(mt, r['start'], 'right'))
        run_hi = np.maximum.accumulate(mhi[i0:]) if r['dir'] == 'up' else None
        run_lo = np.minimum.accumulate(mlo[i0:]) if r['dir'] == 'down' else None
        for ts, p, d, sh in trades[cid]:
            if ts <= r['start'] or ts >= r['end'] - 60: skipped['outside'] += 1; continue
            i = int(np.searchsorted(mt, ts, 'right')) - 1
            if i < i0 or ts - mt[i] > 600: skipped['no coin price'] += 1; continue
            if r['dir'] == 'up' and run_hi[i - i0] >= r['k'] or r['dir'] == 'down' and run_lo[i - i0] <= r['k']: skipped['already touched'] += 1; continue
            k = bisect.bisect_right(dt_, ts) - 1; kr = bisect.bisect_right(rt, ts) - 1
            if k < 0 or ts - dt_[k] > 4 * 3600 or kr < 0 or ts - rt[kr] > 4 * 3600: skipped['no vol'] += 1; continue
            q = p if d > 0 else 1 - p
            if not 0.03 <= q <= 0.97 or q * sh < 5: skipped['price or size'] += 1; continue
            f = fair(r, float(mcl[i]), dv[k] * rr[kr], (r['end'] - ts) / YEAR)
            side_fair = f if d > 0 else 1 - f; won = r['won'] if d > 0 else 1 - r['won']; fee = r['fee'] * q * (1 - q)
            T.append((ts // (7 * 86400), ts // 86400, coin, r['fam'], cid, 'yes' if d > 0 else 'no', q, side_fair - q - fee, (won - q - fee) / (q + fee), q * sh))
print(f"markets {len(rows)}, with trades {sum(1 for c in rows if trades.get(c))}; usable taker trades {len(T):,} worth ${sum(t[9] for t in T):,.0f} over {len({t[0] for t in T})} weeks; skipped {dict(skipped)}")
print(f"volatility ratio to ETH (min, median, max): {({c: tuple(round(x, 2) for x in v) for c, v in ratios.items()})}")
def weekly(sel):
    first = {}
    for t in sorted(sel, key=lambda t: t[0] * 0 + t[1]): first.setdefault((t[4], t[5], t[1]), t)
    wk = defaultdict(list)
    for t in first.values(): wk[t[0]].append(t[8])
    keys = sorted(wk); per = [sum(wk[k]) / len(wk[k]) for k in keys]
    if len(per) < 4: return None
    m = sum(per) / len(per); se = (sum((v - m) ** 2 for v in per) / (len(per) - 1) / len(per)) ** .5; h = len(per) // 2
    xs = list(first.values())
    return dict(n=len(xs), weeks=len(per), mean=m, t=m / se if se else 0, h1=sum(per[:h]) / h, h2=sum(per[h:]) / (len(per) - h), pooled=sum(x[8] for x in xs) / len(xs), price=sum(x[6] for x in xs) / len(xs), edge=sum(x[7] for x in xs) / len(xs), markets=len({x[4] for x in xs}))
def show(name, sel):
    s = weekly(sel)
    print(f"   {name:<34} " + ("too few weeks" if not s else f"signals {s['n']:>5} in {s['markets']:>4} markets, {s['weeks']} weeks  avg price {s['price']:.3f}  avg model edge {s['edge']:+.3f}  return per dollar {s['mean']:+.3f} (t {s['t']:.2f})  halves {s['h1']:+.3f} / {s['h2']:+.3f}  pooled {s['pooled']:+.3f}"))
sig = [t for t in T if t[7] >= THRESHOLD]
print("THE RULE: buy the taker's side when model value - price - fee >= 0.05, hold to resolution")
show("both coins (the test)", sig)
print("for description:")
for c in PRODUCT: show(c, [t for t in sig if t[2] == c])
for fam in ("above", "week", "month"): show(f"family {fam}", [t for t in sig if t[3] == fam])
show("every usable taker trade", T)
show("model says overpriced by 5c+", [t for t in T if t[7] <= -THRESHOLD])
