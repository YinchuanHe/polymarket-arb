"""The option-implied fair value test again, on prices that were really available.

Every executed trade is a price someone actually paid: the taker bought YES at p, or NO at 1-p.
At that moment we could have bought the same side at about the same price. For each trade: the
model's fair value from the BTC minute close just before it and the last completed hour of Deribit's
volatility index, and whether that side paid out. Rule: buy when fair value exceeds price plus taker
fee by a threshold; hold to resolution. One signal per market, side and day; weeks are the clusters.
"""
import sys, json, math, bisect
from collections import defaultdict
import numpy as np
W = sys.argv[1]
rows = {r['cid']: r for r in map(json.loads, open(f'{W}/markets.jsonl'))}
bm = json.load(open(f'{W}/btc_min.json')); dvol = json.load(open(f'{W}/dvol.json'))
mt = np.array([r[0] + 60 for r in bm]); mlo = np.array([r[1] for r in bm]); mhi = np.array([r[2] for r in bm]); mcl = np.array([r[3] for r in bm])
dt_ = [r[0] + 3600 for r in dvol]; dv = [r[1] / 100 for r in dvol]  # an hourly bar is usable once it has closed
N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
YEAR = 365 * 86400
def fair(r, s, sig, tau):
    v = sig * math.sqrt(tau)
    if r['dir'] == 'above': return N((math.log(s / r['k']) - v * v / 2) / v)
    if r['dir'] == 'up':
        b = math.log(r['k'] / s)
        return 1.0 if b <= 0 else N((-b - v * v / 2) / v) + (s / r['k']) * N((-b + v * v / 2) / v)
    a = math.log(s / r['k'])
    return 1.0 if a <= 0 else N((-a + v * v / 2) / v) + (s / r['k']) * N((-a - v * v / 2) / v)
T = []  # week, day, fam, cid, side, q, edge, ret, usd, hours left, distance
skipped = defaultdict(int)
for l in open(f'{W}/trades.jsonl'):
    j = json.loads(l); r = rows.get(j['cid'])
    if not r or not j['trades']: continue
    i0 = int(np.searchsorted(mt, r['start'], 'right'))
    run_hi = np.maximum.accumulate(mhi[i0:]) if r['dir'] == 'up' else None
    run_lo = np.minimum.accumulate(mlo[i0:]) if r['dir'] == 'down' else None
    for ts, p, d, sh in j['trades']:
        if ts <= r['start'] or ts >= r['end'] - 60: skipped['outside'] += 1; continue
        i = int(np.searchsorted(mt, ts, 'right')) - 1
        if i < i0 or ts - mt[i] > 600: skipped['no btc price'] += 1; continue
        if r['dir'] == 'up' and run_hi[i - i0] >= r['k'] or r['dir'] == 'down' and run_lo[i - i0] <= r['k']: skipped['already touched'] += 1; continue
        k = bisect.bisect_right(dt_, ts) - 1
        if k < 0 or ts - dt_[k] > 4 * 3600: skipped['no vol'] += 1; continue
        q = p if d > 0 else 1 - p
        if not 0.03 <= q <= 0.97 or q * sh < 5: skipped['price or size'] += 1; continue
        f = fair(r, float(mcl[i]), dv[k], (r['end'] - ts) / YEAR)
        side_fair = f if d > 0 else 1 - f
        won = r['won'] if d > 0 else 1 - r['won']
        fee = r['fee'] * q * (1 - q)
        T.append((ts // (7 * 86400), ts // 86400, r['fam'], j['cid'], 'yes' if d > 0 else 'no', q, side_fair - q - fee, (won - q - fee) / (q + fee), q * sh, (r['end'] - ts) / 3600, abs(math.log(r['k'] / float(mcl[i])))))
print(f"usable taker trades {len(T):,} worth ${sum(t[8] for t in T):,.0f} in {len({t[3] for t in T})} markets over {len({t[0] for t in T})} weeks; skipped {dict(skipped)}")
def weekly(sel):
    """One observation per market, side and day (its first trade), then weekly means."""
    first = {}
    for t in sel:
        first.setdefault((t[3], t[4], t[1]), t)
    wk = defaultdict(list)
    for t in first.values(): wk[t[0]].append(t[7])
    per = [sum(v) / len(v) for v in wk.values()]
    if len(per) < 3: return None
    m = sum(per) / len(per); se = (sum((v - m) ** 2 for v in per) / (len(per) - 1) / len(per)) ** 0.5
    xs = list(first.values())
    return dict(n=len(xs), weeks=len(per), q=sum(x[5] for x in xs) / len(xs), ret=sum(x[7] for x in xs) / len(xs), m=m, se=se, up=sum(v > 0 for v in per))
print("\nWHAT TAKERS EARNED, by how the model saw the trade (edge = model fair value - price - fee)")
print(f"{'model edge':>16} {'signals':>7} {'weeks':>5} {'avg price':>9} {'return/$':>9} {'weekly mean':>11} {'(se)':>6} {'weeks up':>8} {'$ traded':>12}")
for lo, hi in ((-9, -0.10), (-0.10, -0.05), (-0.05, -0.02), (-0.02, 0.02), (0.02, 0.05), (0.05, 0.10), (0.10, 9)):
    sel = [t for t in T if lo <= t[6] < hi]; s = weekly(sel)
    if s: print(f"{f'{lo:+.2f} to {hi:+.2f}' if abs(lo) < 9 and hi < 9 else ('below -0.10' if lo < -1 else 'above +0.10'):>16} {s['n']:>7} {s['weeks']:>5} {s['q']:>9.3f} {100*s['ret']:>+8.1f}% {100*s['m']:>+10.1f}% {100*s['se']:>6.1f} {s['up']:>4}/{s['weeks']:<3} {sum(t[8] for t in sel):>12,.0f}")
print("\nTRADING RULE: buy when edge exceeds the threshold")
print(f"{'family':<7} {'hours left':>10} {'thresh':>6} {'signals':>7} {'weeks':>5} {'avg price':>9} {'return/$':>9} {'weekly mean':>11} {'(se)':>6} {'weeks up':>8} {'$/day available':>15}")
days = len({t[1] for t in T})
for fam in ('above', 'week', 'month', 'all'):
    for h_lo, h_hi, label in ((0, 1e9, 'any'), (0, 24, '< 24'), (24, 72, '24-72'), (72, 1e9, '> 72')):
        for th in (0.03, 0.05, 0.08, 0.12):
            if label != 'any' and th not in (0.05,): continue
            sel = [t for t in T if t[6] > th and (fam == 'all' or t[2] == fam) and h_lo <= t[9] < h_hi]; s = weekly(sel)
            if s and s['n'] >= 25:
                print(f"{fam:<7} {label:>10} {th:>6.2f} {s['n']:>7} {s['weeks']:>5} {s['q']:>9.3f} {100*s['ret']:>+8.1f}% {100*s['m']:>+10.1f}% {100*s['se']:>6.1f} {s['up']:>4}/{s['weeks']:<3} {sum(t[8] for t in sel)/days:>15,.0f}")
print("\nBY SIDE AND PRICE at threshold 0.05 (all families)")
for side in ('yes', 'no'):
    for lo, hi in ((0.03, 0.2), (0.2, 0.5), (0.5, 0.8), (0.8, 0.97)):
        s = weekly([t for t in T if t[6] > 0.05 and t[4] == side and lo <= t[5] < hi])
        if s and s['n'] >= 25: print(f"  buy {side:<3} priced {lo:.2f}-{hi:.2f}: signals {s['n']:>5}, weeks {s['weeks']}, return/$ {100*s['ret']:+.1f}%, weekly mean {100*s['m']:+.1f}% (se {100*s['se']:.1f}), weeks up {s['up']}/{s['weeks']}")
print("\nFIRST HALF vs SECOND HALF of the period at threshold 0.05 (all families)")
wks = sorted({t[0] for t in T}); cut = wks[len(wks) // 2]
for name, sel in (('first half', [t for t in T if t[6] > 0.05 and t[0] < cut]), ('second half', [t for t in T if t[6] > 0.05 and t[0] >= cut])):
    s = weekly(sel)
    if s: print(f"  {name}: signals {s['n']}, weeks {s['weeks']}, return/$ {100*s['ret']:+.1f}%, weekly mean {100*s['m']:+.1f}% (se {100*s['se']:.1f}), weeks up {s['up']}/{s['weeks']}")
