"""Trial 29: the options rule with a limit on the time left at entry. Plan in PLAN.txt, written first.

Usage: backtest.py WORK, the directory research/opt_stops/collect.py and crypto_targets/collect_trades.py fill.

The signals and the exit at fair value are trial 28's (research/opt_stops/backtest.py): bought at the taker
trade that shows the signal, sold at the first later taker sale of the same side at or above model value after
the fee, otherwise paid at the market's result. The first lines printed must match that report: 3,635 signals,
+9.8% a dollar.
"""
import sys, json, math, bisect
from collections import defaultdict
import numpy as np

W = sys.argv[1]
rows = {r['cid']: r for r in map(json.loads, open(f'{W}/markets.jsonl'))}
bm = json.load(open(f'{W}/btc_min.json')); dvol = json.load(open(f'{W}/dvol.json'))
mt = np.array([r[0] + 60 for r in bm]); mlo = np.array([r[1] for r in bm]); mhi = np.array([r[2] for r in bm]); mcl = np.array([r[3] for r in bm])
dt_ = [r[0] + 3600 for r in dvol]; dv = [r[1] / 100 for r in dvol]
N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
YEAR, DAY, WEEK, HOUR = 365 * 86400, 86400, 7 * 86400, 3600
LIMITS = (24, 72, 168, None)  # hours left at entry; None is no limit
RANGES = ((0, 24), (24, 72), (72, 168), (168, 1e9))


def fair(r, s, sig, tau):
    v = sig * math.sqrt(tau)
    if v <= 0: return None
    if r['dir'] == 'above': return N((math.log(s / r['k']) - v * v / 2) / v)
    if r['dir'] == 'up':
        b = math.log(r['k'] / s)
        return 1.0 if b <= 0 else N((-b - v * v / 2) / v) + (s / r['k']) * N((-b + v * v / 2) / v)
    a = math.log(s / r['k'])
    return 1.0 if a <= 0 else N((-a + v * v / 2) / v) + (s / r['k']) * N((-a - v * v / 2) / v)


S = []
for line in open(f'{W}/trades.jsonl'):
    j = json.loads(line); r = rows.get(j['cid'])
    if not r or not j['trades']: continue
    i0 = int(np.searchsorted(mt, r['start'], 'right'))
    run_hi = np.maximum.accumulate(mhi[i0:]) if r['dir'] == 'up' else None
    run_lo = np.minimum.accumulate(mlo[i0:]) if r['dir'] == 'down' else None
    over = r['closed'] or r['end']
    tape = []
    for ts, p, d, sh in j['trades']:
        i = int(np.searchsorted(mt, ts, 'right')) - 1
        k = bisect.bisect_right(dt_, ts) - 1
        priced = i >= i0 and ts - mt[i] <= 600 and k >= 0 and ts - dt_[k] <= 4 * 3600 and ts < r['end']
        touched = i >= i0 and (r['dir'] == 'up' and run_hi[i - i0] >= r['k'] or r['dir'] == 'down' and run_lo[i - i0] <= r['k'])
        fy = 1.0 if touched else fair(r, float(mcl[i]), dv[k], (r['end'] - ts) / YEAR) if priced else None
        tape.append((ts, p, d, sh, fy, i, k, touched))
    seen = set()
    for n, (ts, p, d, sh, fy, i, k, touched) in enumerate(tape):
        if ts <= r['start'] or ts >= r['end'] - 60 or not (i >= i0 and ts - mt[i] <= 600) or touched: continue
        if not (k >= 0 and ts - dt_[k] <= 4 * 3600) or fy is None: continue
        q = p if d > 0 else 1 - p
        if not 0.03 <= q <= 0.97 or q * sh < 5: continue
        fee = r['fee'] * q * (1 - q)
        edge = (fy if d > 0 else 1 - fy) - q - fee
        key = (d, ts // DAY)
        if edge <= 0.05 or key in seen: continue
        seen.add(key)
        cost, won = q + fee, (r['won'] if d > 0 else 1 - r['won'])
        ret, out_ts, via = (won - cost) / cost, over, 'end'
        for ts2, p2, d2, sh2, fy2, *_ in tape[n + 1:]:
            if ts2 > over: break
            s = p2 if d > 0 else 1 - p2
            f = None if fy2 is None else (fy2 if d > 0 else 1 - fy2)
            out = s - r['fee'] * s * (1 - s)
            if d2 != d and f is not None and out >= f:
                ret, out_ts, via = (out - cost) / cost, ts2, 'fair'
                break
        S.append(dict(week=ts // WEEK, ts=ts, cid=j['cid'], fam=r['fam'], bear=(r['dir'] == 'down') == (d > 0), left=(r['end'] - ts) / HOUR,
                      ret=ret, out=out_ts, via=via, days=(out_ts - ts) / DAY))

weeks = sorted({s['week'] for s in S}); cut = weeks[len(weeks) // 2]
pct = lambda xs, p: float(np.percentile(xs, p)) if len(xs) else float('nan')


def weekly(sel):
    wk = defaultdict(list)
    for s in sel: wk[s['week']].append(s['ret'])
    per = [sum(v) / len(v) for v in wk.values()]
    if len(per) < 3: return float('nan'), float('nan'), 0, len(per)
    m = sum(per) / len(per); se = (sum((v - m) ** 2 for v in per) / (len(per) - 1) / len(per)) ** 0.5
    return m, se, sum(v > 0 for v in per), len(per)


def line(label, sel):
    m, se, up, n = weekly(sel)
    h1, h2 = weekly([s for s in sel if s['week'] < cut])[0], weekly([s for s in sel if s['week'] >= cut])[0]
    days = [s['days'] for s in sel]
    fam = defaultdict(int)
    for s in sel: fam[s['fam']] += 1
    print(f"{label:<16} {len(sel):>7} {100*m:>+10.1f}% {100*se:>6.1f} {up:>4}/{n:<3} {100*h1:>+9.1f}% {100*h2:>+10.1f}% {pct(days, 50):>8.1f} {pct(days, 90):>6.1f} "
          f"{100*sum(s['via'] == 'fair' for s in sel)/max(len(sel), 1):>11.0f}% {100*sum(s['via'] == 'end' for s in sel)/max(len(sel), 1):>9.0f}%   "
          f"{fam['above']}/{fam['week']}/{fam['month']}")
    return m, h1, h2


m_all = weekly(S)
print(f"signals {len(S):,} in {len({s['cid'] for s in S})} markets over {len(weeks)} weeks; FAIR weekly mean {100*m_all[0]:+.1f}% (se {100*m_all[1]:.1f})")
head = f"{'':<16} {'signals':>7} {'weekly mean':>11} {'(se)':>6} {'weeks up':>8} {'first half':>10} {'second half':>11} {'days held':>9} {'p90':>6} {'sold at fair':>12} {'to the end':>10}   daily/week/month"
print("\n1. RETURN PER DOLLAR STAKED under the exit at fair value, by the limit on hours left at entry")
print(head)
name = lambda h: 'no limit' if h is None else f"up to {h} h"
ok = {}
for h in LIMITS:
    ok[h] = line(name(h), [s for s in S if h is None or s['left'] <= h])
print("\n   by separate range of hours left at entry")
print(head)
for lo, hi in RANGES:
    line(f"{lo} to {hi} h" if hi < 1e9 else f"over {lo} h", [s for s in S if lo < s['left'] <= hi])

print("\n2. BOOK with opt1's rules: $1,000, $20 a signal, two a market, $300 deployed, $150 one way, exit at fair value")


def book(sel, stake=20.0):
    held, curve, pnl, taken, area, last = [], [], 0.0, 0, 0.0, None

    def advance(to):
        nonlocal area, last
        if last is not None: area += len(held) * stake * (to - last)
        last = to

    def release(until):
        nonlocal pnl
        for h in sorted((h for h in held if h['out'] <= until), key=lambda h: h['out']):
            advance(h['out']); held.remove(h)
            pnl += stake * h['ret']; curve.append((h['out'], pnl))

    first_ts = min(s['ts'] for s in S)
    for s in sorted(sel, key=lambda s: s['ts']):
        release(s['ts'])
        if (sum(h['cid'] == s['cid'] for h in held) >= 2 or stake * (len(held) + 1) > 300
                or stake * (sum(h['bear'] == s['bear'] for h in held) + 1) > 150): continue
        advance(s['ts']); held.append(s); taken += 1
    release(float('inf'))
    peak = worst = 0.0
    for _, v in curve:
        peak = max(peak, v); worst = max(worst, peak - v)
    first = next((v for t, v in reversed(curve) if t < cut * WEEK), 0.0)
    span = (max(s['out'] for s in S) - first_ts) / DAY
    return taken, area / (last - first_ts), pnl, worst, first, pnl - first, span


print(f"{'limit':<12} {'taken':>6} {'avg deployed':>12} {'profit':>9} {'worst fall':>10} {'profit/fall':>11} {'first half':>10} {'second half':>11} {'per $100 deployed a day':>23}")
ratio = {}
for h in LIMITS:
    taken, deployed, pnl, worst, a, b, span = book([s for s in S if h is None or s['left'] <= h])
    ratio[h] = pnl / worst if worst else float('inf')
    print(f"{name(h):<12} {taken:>6} {deployed:>12.0f} {pnl:>+9.0f} {worst:>10.0f} {ratio[h]:>11.2f} {a:>+10.0f} {b:>+11.0f} {100 * pnl / (deployed * span) if deployed else float('nan'):>+22.2f}")
print("   (realised P&L only: positions are not marked while open)")

passing = [h for h in LIMITS[:-1] if all(v > 0 for v in ok[h]) and ratio[h] >= ratio[None]]
print("\n3. THE RULE: a limit needs a return above zero over all weeks and in each half, and profit over worst fall at least the unlimited book's")
print("   " + (f"the limit for paper is {name(min(passing))}" if passing else "no limit meets it: the horizon is left as it is"))
