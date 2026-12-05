"""Do option-implied probabilities beat Polymarket's Bitcoin target-price markets? (logged prices: MISLEADING)

Kept as a warning. This version trades at the hourly prices Polymarket logs, which are midpoints.
When a book is empty or very wide the midpoint is not a price anyone could trade at, and a rule that
buys "the first time the model disagrees" picks exactly those moments. It shows +30-50% per dollar;
backtest_trades.py, on prices that were really paid, shows that this is not there.


Fair value at each hour from spot S (Coinbase), Deribit's implied volatility index (annualised) and
the time left, with zero rates and the usual lognormal drift:
  above K at expiry:   N(d2)
  touch K before end:  first-passage probability of a drifting Brownian motion (exact for constant vol)
Then (1) which is the better forecast, market price or model, and (2) a trading rule: the first time the
model disagrees with the market by more than a threshold after costs, buy the cheap side and hold to
resolution. Costs: one cent over the logged price plus the taker fee. Errors are clustered by calendar
week, because every market in a week rides the same Bitcoin path.
"""
import sys, json, math, bisect
from collections import defaultdict
W = sys.argv[1]
rows = [json.loads(l) for l in open(f'{W}/markets.jsonl')]
btc = json.load(open(f'{W}/btc.json')); dvol = json.load(open(f'{W}/dvol.json'))
bt = [r[0] + 3600 for r in btc]; bc = [r[4] for r in btc]  # the close is known at the end of the hour
dt_ = [r[0] for r in dvol]; dv = [r[1] / 100 for r in dvol]
N = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))
YEAR = 365 * 86400
def at(ts, xs, ys):
    i = bisect.bisect_right(xs, ts) - 1
    return ys[i] if i >= 0 and ts - xs[i] < 3 * 3600 else None
def fair(r, s, sig, tau):
    v = sig * math.sqrt(tau)
    if v <= 0: return None
    if r['dir'] == 'above':
        return N((math.log(s / r['k']) - v * v / 2) / v)
    if r['dir'] == 'up':
        if s >= r['k']: return 1.0
        b = math.log(r['k'] / s)
        return N((-b - v * v / 2) / v) + (s / r['k']) * N((-b + v * v / 2) / v)
    if s <= r['k']: return 1.0
    a = math.log(s / r['k'])
    return N((-a + v * v / 2) / v) + (s / r['k']) * N((-a - v * v / 2) / v)
obs = []      # (week, fam, dir, distance, market p, model f, won, hours left)
signals = []  # first crossing per market, direction and threshold
TH = (0.03, 0.05, 0.08, 0.12)
for r in rows:
    if len(r['path']) < 5: continue
    last = r['closed'] or r['end']
    seen = set()
    for t, p in r['path']:
        if t >= min(r['end'], last) - 1800 or t < r['start'] + 3600: continue
        s, sig = at(t, bt, bc), at(t, dt_, dv)
        if s is None or sig is None or not 0.03 <= p <= 0.97: continue
        tau = (r['end'] - t) / YEAR
        f = fair(r, s, sig, tau)
        if f is None or f >= 0.999 and r['dir'] != 'above': continue  # already through the barrier on the hourly close
        week = t // (7 * 86400); dist = abs(math.log(r['k'] / s)); hrs = (r['end'] - t) / 3600
        if (t // 3600) % 6 == 0: obs.append((week, r['fam'], r['dir'], dist, p, f, r['won'], hrs))
        fee = r['fee'] * p * (1 - p)
        for th in TH:
            for side in ('yes', 'no'):
                if (th, side) in seen: continue
                cost = (p if side == 'yes' else 1 - p) + 0.01 + fee
                edge = (f if side == 'yes' else 1 - f) - cost
                if edge > th and cost < 0.99:
                    seen.add((th, side))
                    won = r['won'] if side == 'yes' else 1 - r['won']
                    signals.append((th, side, week, r['fam'], r['dir'], dist, cost, edge, (won - cost) / cost, hrs))
print(f"markets {len(rows)}, six-hourly observations {len(obs)}, weeks {len({o[0] for o in obs})}")
def ll(xs): return -sum(math.log(min(max(q if w else 1 - q, 1e-4), 1)) for q, w in xs) / len(xs)
print("\nFORECAST QUALITY (log loss, lower is better; Brier in brackets)")
for fam in ('above', 'week', 'month'):
    o = [x for x in obs if x[1] == fam]
    if not o: continue
    br = lambda i: sum((x[i] - x[6]) ** 2 for x in o) / len(o)
    blend = [((x[4] + x[5]) / 2, x[6]) for x in o]
    print(f"  {fam:<6} n {len(o):>6}: market {ll([(x[4], x[6]) for x in o]):.4f} [{br(4):.4f}]   model {ll([(x[5], x[6]) for x in o]):.4f} [{br(5):.4f}]   50/50 blend {ll(blend):.4f}")
print("\nCALIBRATION of the market price, touch markets, by how far the target is from spot")
print(f"{'family dir':<12} {'distance':>10} {'n':>6} {'weeks':>5} {'market':>7} {'model':>7} {'happened':>8} {'market err':>10} {'(se)':>6}")
for fam in ('week', 'month'):
    for d in ('up', 'down'):
        for lo, hi in ((0, 0.04), (0.04, 0.08), (0.08, 0.15), (0.15, 0.30), (0.30, 9)):
            o = [x for x in obs if x[1] == fam and x[2] == d and lo <= x[3] < hi]
            if len(o) < 40: continue
            wk = defaultdict(list)
            for x in o: wk[x[0]].append(x[6] - x[4])
            per = [sum(v) / len(v) for v in wk.values()]; m = sum(per) / len(per)
            se = (sum((v - m) ** 2 for v in per) / max(len(per) - 1, 1) / len(per)) ** 0.5
            print(f"{fam + ' ' + d:<12} {f'{100*lo:.0f}-{min(100*hi,99):.0f}%':>10} {len(o):>6} {len(wk):>5} {sum(x[4] for x in o)/len(o):>7.3f} {sum(x[5] for x in o)/len(o):>7.3f} {sum(x[6] for x in o)/len(o):>8.3f} {100*m:>+9.1f}c {100*se:>6.1f}")
print("\nTRADING RULE: first time the model beats the market by the threshold after costs; $1 per signal, held to resolution")
print(f"{'family':<7} {'side':<4} {'thresh':>6} {'signals':>7} {'weeks':>5} {'avg cost':>8} {'avg edge':>8} {'return/$':>9} {'weekly mean':>11} {'(se)':>6} {'weeks up':>8}")
for fam in ('above', 'week', 'month', 'all'):
    for side in ('yes', 'no', 'both'):
        for th in TH:
            s = [x for x in signals if x[0] == th and (side == 'both' or x[1] == side) and (fam == 'all' or x[3] == fam)]
            if len(s) < 25: continue
            wk = defaultdict(list)
            for x in s: wk[x[2]].append(x[8])
            per = [sum(v) / len(v) for v in wk.values()]; m = sum(per) / len(per)
            se = (sum((v - m) ** 2 for v in per) / max(len(per) - 1, 1) / len(per)) ** 0.5
            print(f"{fam:<7} {side:<4} {th:>6.2f} {len(s):>7} {len(wk):>5} {sum(x[6] for x in s)/len(s):>8.3f} {sum(x[7] for x in s)/len(s):>8.3f} {100*sum(x[8] for x in s)/len(s):>+8.1f}% {100*m:>+10.1f}% {100*se:>6.1f} {sum(v > 0 for v in per):>4}/{len(per)}")
print("\nTHE POST'S TWO CLAIMS (monthly touch markets)")
for label, d, lo, hi, side in (("near target, about 6% away: buy YES", 'up', 0.04, 0.08, 'yes'), ("far target, about 25% away: buy NO", 'up', 0.18, 0.32, 'no'),
                               ("near target below, about 6% away: buy YES", 'down', 0.04, 0.08, 'yes'), ("far target below, about 25% away: buy NO", 'down', 0.18, 0.32, 'no')):
    o = [x for x in obs if x[1] == 'month' and x[2] == d and lo <= x[3] < hi]
    if not o: print(f"  {label}: no observations"); continue
    wk = defaultdict(list)
    for x in o:
        price = x[4] if side == 'yes' else 1 - x[4]; won = x[6] if side == 'yes' else 1 - x[6]
        wk[x[0]].append(won - price)
    per = [sum(v) / len(v) for v in wk.values()]; m = sum(per) / len(per)
    se = (sum((v - m) ** 2 for v in per) / max(len(per) - 1, 1) / len(per)) ** 0.5
    mp = sum((x[4] if side == 'yes' else 1 - x[4]) for x in o) / len(o); mf = sum((x[5] if side == 'yes' else 1 - x[5]) for x in o) / len(o)
    print(f"  {label}: n {len(o)}, weeks {len(wk)}; market price of that side {mp:.3f}, model {mf:.3f}, paid out {sum((x[6] if side == 'yes' else 1 - x[6]) for x in o)/len(o):.3f}; edge at market price {100*m:+.1f}c (se {100*se:.1f})")
