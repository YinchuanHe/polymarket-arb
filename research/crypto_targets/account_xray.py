"""Does the account's Bitcoin target-price trading look like 'buy what options say is cheap, sell when it catches up'?
For each of its trades: the option-model fair value at that minute, the side it took, and what that side paid."""
import sys, json, math, bisect
from collections import defaultdict
import numpy as np
W = sys.argv[1]
rows = {r['cid']: r for r in map(json.loads, open(f'{W}/markets.jsonl'))}
bm = json.load(open(f'{W}/btc_min.json')); dvol = json.load(open(f'{W}/dvol.json'))
mt = np.array([r[0] + 60 for r in bm]); mcl = np.array([r[3] for r in bm])
dt_ = [r[0] + 3600 for r in dvol]; dv = [r[1] / 100 for r in dvol]
N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2))); YEAR = 365 * 86400
def fair(r, s, sig, tau):
    v = sig * math.sqrt(max(tau, 1e-9))
    if r['dir'] == 'above': return N((math.log(s / r['k']) - v * v / 2) / v)
    if r['dir'] == 'up':
        b = math.log(r['k'] / s)
        return 1.0 if b <= 0 else N((-b - v * v / 2) / v) + (s / r['k']) * N((-b + v * v / 2) / v)
    a = math.log(s / r['k'])
    return 1.0 if a <= 0 else N((-a + v * v / 2) / v) + (s / r['k']) * N((-a - v * v / 2) / v)
T = []  # fam, dir, action, token side, price, model fair of that token, won, usd, hours left, distance, ts, cid
for l in open(f'{W}/wallet_trades.jsonl'):
    j = json.loads(l); r = rows[j['cid']]
    for t in j['trades']:
        ts = int(t['timestamp'])
        if not r['start'] < ts < r['end']: continue
        i = int(np.searchsorted(mt, ts, 'right')) - 1; k = bisect.bisect_right(dt_, ts) - 1
        if i < 0 or k < 0: continue
        s = float(mcl[i]); f = fair(r, s, dv[k], (r['end'] - ts) / YEAR)
        yes = t['outcome_index'] == 0
        tok_fair = f if yes else 1 - f; won = r['won'] if yes else 1 - r['won']
        price = float(t['price']); usd = price * float(t['size'])
        T.append((r['fam'], r['dir'], t['side'], 'yes' if yes else 'no', price, tok_fair, won, usd, (r['end'] - ts) / 3600, math.log(r['k'] / s), ts, j['cid']))
tot = sum(t[7] for t in T)
import os, re, time
if os.path.exists(f'{W}/wallet_positions_all.json'):
    pos = json.load(open(f'{W}/wallet_positions_all.json'))
    MONTH = r'(january|february|march|april|may|june|july|august|september|october|november|december)'
    def family(slug):
        s = re.sub(MONTH + r'(-\d+)*', 'M', slug or ''); s = re.sub(r'\d{4}-\d{2}-\d{2}', '#', s); s = re.sub(r'\d[\d,.]*[kmb]?', '#', s)
        return re.sub(r'(-#)+', '-#', s)[:50]
    fam = defaultdict(lambda: [0, 0.0]); month = defaultdict(float)
    for p in pos:
        a = fam[family(p.get('event_slug'))]; a[0] += 1; a[1] += float(p['total_pnl'])
        t = p.get('last_event_at')
        if isinstance(t, (int, float)): month[time.strftime('%Y-%m', time.gmtime(t))] += float(p['total_pnl'])
    print(f"ALL MARKETS: {len(pos)} positions, profit ${sum(float(p['total_pnl']) for p in pos):,.0f} after fees")
    for k, a in sorted(fam.items(), key=lambda kv: -abs(kv[1][1]))[:12]: print(f"  {k:<52} {a[0]:>5} positions  {a[1]:>+11,.0f}")
    print("  by month of last activity:", {k: round(v) for k, v in sorted(month.items())})
    print("\nBITCOIN TARGET MARKETS in this dataset")
print(f"trades {len(T):,} worth ${tot:,.0f} in {len({t[11] for t in T})} markets")
buys = [t for t in T if t[2] == 'BUY']; sells = [t for t in T if t[2] == 'SELL']
print(f"buys ${sum(t[7] for t in buys):,.0f} ({len(buys)} trades), sells ${sum(t[7] for t in sells):,.0f} ({len(sells)} trades)")
w = lambda sel, fn: sum(fn(t) * t[7] for t in sel) / max(sum(t[7] for t in sel), 1e-9)
print("\nBUYS, dollar-weighted")
print(f"{'group':<34} {'$ bought':>11} {'avg price':>9} {'model fair':>10} {'model edge':>10} {'edge>0 $':>8} {'paid out':>8} {'return held':>11}")
def line(name, sel):
    if sum(t[7] for t in sel) < 5000: return
    usd = sum(t[7] for t in sel); shares = sum(t[7] / t[4] for t in sel)
    print(f"{name:<34} {usd:>11,.0f} {usd/shares:>9.3f} {sum(t[5]*t[7]/t[4] for t in sel)/shares:>10.3f} {100*(sum(t[5]*t[7]/t[4] for t in sel)/shares - usd/shares):>+9.1f}c {100*sum(t[7] for t in sel if t[5] > t[4])/usd:>7.0f}% {sum(t[6]*t[7]/t[4] for t in sel)/shares:>8.3f} {100*(sum(t[6]*t[7]/t[4] for t in sel)/usd - 1):>+10.1f}%")
line('all buys', buys)
for fam in ('above', 'week', 'month'):
    for tok in ('yes', 'no'):
        line(f'{fam}: buy {tok}', [t for t in buys if t[0] == fam and t[3] == tok])
print("  monthly and weekly touch markets by how far the target is:")
for tok in ('yes', 'no'):
    for lo, hi in ((0, 0.04), (0.04, 0.08), (0.08, 0.15), (0.15, 0.30), (0.30, 9)):
        line(f'   buy {tok}, target {100*lo:.0f}-{min(100*hi,99):.0f}% away', [t for t in buys if t[0] != 'above' and t[3] == tok and lo <= abs(t[9]) < hi])
print("  by price paid:")
for lo, hi in ((0, 0.05), (0.05, 0.2), (0.2, 0.5), (0.5, 0.8), (0.8, 0.95), (0.95, 1.01)):
    line(f'   price {lo:.2f}-{hi:.2f}', [t for t in buys if lo <= t[4] < hi])
print("  by time left when bought:")
for lo, hi, name in ((0, 6, '< 6 h'), (6, 24, '6-24 h'), (24, 72, '1-3 days'), (72, 240, '3-10 days'), (240, 1e9, '> 10 days')):
    line(f'   {name}', [t for t in buys if lo <= t[8] < hi])
print("\nSELLS, dollar-weighted (model edge of selling = price received - model fair)")
if sells:
    usd = sum(t[7] for t in sells); shares = sum(t[7] / t[4] for t in sells)
    print(f"  ${usd:,.0f} at avg price {usd/shares:.3f}; model fair {sum(t[5]*t[7]/t[4] for t in sells)/shares:.3f}; sold above model fair: {100*sum(t[7] for t in sells if t[4] > t[5])/usd:.0f}% of dollars; those shares later paid {sum(t[6]*t[7]/t[4] for t in sells)/shares:.3f}")
# round trips: per market and token, did it sell before the end?
by = defaultdict(lambda: [0.0, 0.0])
for t in T: by[(t[11], t[3])][0 if t[2] == 'BUY' else 1] += t[7] / t[4]
sold_share = sum(min(b, s) for b, s in by.values()) / max(sum(b for b, s in by.values()), 1e-9)
print(f"\nshares bought that were sold again before resolution: {100*sold_share:.0f}%")
sizes = sorted(t[7] for t in T)
print(f"trade size: median ${sizes[len(sizes)//2]:.0f}, 90th pct ${sizes[int(len(sizes)*0.9)]:.0f}, largest ${sizes[-1]:,.0f}; trades per active day {len(T)/len({t[10]//86400 for t in T}):.0f}")
