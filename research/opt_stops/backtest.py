"""Trial 27: the options rule's entries (trial 13) with a stop, on executed prices. Plan in PLAN.txt, written first.

Usage: backtest.py WORK, where WORK holds markets.jsonl, trades.jsonl, btc_min.json and dvol.json as
research/crypto_targets/collect.py and collect_trades.py write them.

A signal is bought at the price of the taker trade that shows it. It can be sold only at a later trade in which
a taker sold the same side, since a bid was there then. Each policy is followed through the market's later
trades; what is not sold is paid at the market's real result.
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
YEAR, DAY, WEEK = 365 * 86400, 86400, 7 * 86400
STOPS = {'P20': 0.2, 'P30': 0.3, 'P50': 0.5}
POLICIES = ('HOLD', 'FAIR', 'P20', 'P30', 'P50', 'M', 'B')
BUCKETS = ((0.03, 0.2), (0.2, 0.5), (0.5, 0.8), (0.8, 0.9701))


def fair(r, s, sig, tau):
    """Model chance of YES: trial 13's formulas."""
    v = sig * math.sqrt(tau)
    if v <= 0: return None
    if r['dir'] == 'above': return N((math.log(s / r['k']) - v * v / 2) / v)
    if r['dir'] == 'up':
        b = math.log(r['k'] / s)
        return 1.0 if b <= 0 else N((-b - v * v / 2) / v) + (s / r['k']) * N((-b + v * v / 2) / v)
    a = math.log(s / r['k'])
    return 1.0 if a <= 0 else N((-a + v * v / 2) / v) + (s / r['k']) * N((-a - v * v / 2) / v)


S = []  # one dict per signal
skipped = defaultdict(int)
for line in open(f'{W}/trades.jsonl'):
    j = json.loads(line); r = rows.get(j['cid'])
    if not r or not j['trades']: continue
    i0 = int(np.searchsorted(mt, r['start'], 'right'))
    run_hi = np.maximum.accumulate(mhi[i0:]) if r['dir'] == 'up' else None
    run_lo = np.minimum.accumulate(mlo[i0:]) if r['dir'] == 'down' else None
    over = r['closed'] or r['end']
    # every trade with what the model says of YES at that moment (None when it cannot be priced)
    tape = []
    for ts, p, d, sh in j['trades']:
        i = int(np.searchsorted(mt, ts, 'right')) - 1
        k = bisect.bisect_right(dt_, ts) - 1
        priced = i >= i0 and ts - mt[i] <= 600 and k >= 0 and ts - dt_[k] <= 4 * 3600 and ts < r['end']
        touched = i >= i0 and (r['dir'] == 'up' and run_hi[i - i0] >= r['k'] or r['dir'] == 'down' and run_lo[i - i0] <= r['k'])
        fy = 1.0 if touched else fair(r, float(mcl[i]), dv[k], (r['end'] - ts) / YEAR) if priced else None
        tape.append((ts, p, d, sh, fy, i, k, priced, touched))
    seen = set()
    for n, (ts, p, d, sh, fy, i, k, priced, touched) in enumerate(tape):
        if ts <= r['start'] or ts >= r['end'] - 60: skipped['outside'] += 1; continue
        if not (i >= i0 and ts - mt[i] <= 600): skipped['no btc price'] += 1; continue
        if touched: skipped['already touched'] += 1; continue
        if not (k >= 0 and ts - dt_[k] <= 4 * 3600): skipped['no vol'] += 1; continue
        q = p if d > 0 else 1 - p
        if not 0.03 <= q <= 0.97 or q * sh < 5: skipped['price or size'] += 1; continue
        if fy is None: skipped['no vol'] += 1; continue
        fee = r['fee'] * q * (1 - q)
        edge = (fy if d > 0 else 1 - fy) - q - fee
        key = (d, ts // DAY)
        if edge <= 0.05 or key in seen: continue
        seen.add(key)
        cost, won = q + fee, (r['won'] if d > 0 else 1 - r['won'])
        bear = (r['dir'] == 'down') == (d > 0)  # the bet wins when Bitcoin falls
        # B: the first minute that closes one daily standard deviation against the bet
        level = float(mcl[i]) * math.exp((1 if bear else -1) * dv[k] / math.sqrt(365))
        i_end = int(np.searchsorted(mt, over, 'right'))
        path = mcl[i + 1:i_end]
        hit = np.nonzero(path >= level if bear else path <= level)[0]
        b_ts = int(mt[i + 1 + hit[0]]) if len(hit) else None
        state = {name: {'trig': None, 'ret': None, 'ts': None, 'via': None} for name in POLICIES}
        open_ = set(POLICIES) - {'HOLD'}
        for ts2, p2, d2, sh2, fy2, *_ in tape[n + 1:]:
            if not open_: break
            if ts2 > over: break
            s = p2 if d > 0 else 1 - p2
            f = None if fy2 is None else (fy2 if d > 0 else 1 - fy2)
            sale = d2 != d  # a taker sold our side: a bid was there
            out = s - r['fee'] * s * (1 - s)
            at_fair = sale and f is not None and out >= f
            for name in list(open_):
                st = state[name]
                if st['trig'] is None and name != 'FAIR':
                    if (name in STOPS and s <= q * (1 - STOPS[name]) or name == 'M' and f is not None and f <= q
                            or name == 'B' and b_ts is not None and ts2 >= b_ts):
                        st['trig'] = ts2
                if sale and (at_fair or st['trig'] is not None):
                    st.update(ret=(out - cost) / cost, ts=ts2, via='fair' if at_fair else 'stop')
                    open_.discard(name)
        for name in POLICIES:
            st = state[name]
            if st['ret'] is None:
                st.update(ret=(won - cost) / cost, ts=over, via='end')
        S.append(dict(week=ts // WEEK, ts=ts, cid=j['cid'], fam=r['fam'], side=d, q=q, edge=edge, bear=bear, usd=q * sh, **{n_: state[n_] for n_ in POLICIES}))

print(f"signals {len(S):,} in {len({s['cid'] for s in S})} markets over {len({s['week'] for s in S})} weeks; "
      f"trades passed over {dict(skipped)}")
weeks = sorted({s['week'] for s in S}); cut = weeks[len(weeks) // 2]
pct = lambda xs, p: float(np.percentile(xs, p)) if len(xs) else float('nan')


def weekly(values):
    """values: (week, number). Mean of weekly means, its standard error, weeks above zero."""
    wk = defaultdict(list)
    for w, v in values: wk[w].append(v)
    per = [sum(v) / len(v) for v in wk.values()]
    if len(per) < 3: return None
    m = sum(per) / len(per); se = (sum((v - m) ** 2 for v in per) / (len(per) - 1) / len(per)) ** 0.5
    return m, se, sum(v > 0 for v in per), len(per)


print("\n1. RETURN PER DOLLAR STAKED, after fees (mean of weekly means)")
print(f"{'policy':<6} {'all signals':>11} {'weekly mean':>11} {'(se)':>6} {'weeks up':>8} {'first half':>10} {'second half':>11} {'sold at fair':>12} {'stopped':>8} {'to the end':>10}")
mean_ret = {}
for name in POLICIES:
    m, se, up, n = weekly([(s['week'], s[name]['ret']) for s in S])
    h1 = weekly([(s['week'], s[name]['ret']) for s in S if s['week'] < cut]); h2 = weekly([(s['week'], s[name]['ret']) for s in S if s['week'] >= cut])
    via = defaultdict(int)
    for s in S: via[s[name]['via']] += 1
    mean_ret[name] = (m, h1[0], h2[0])
    print(f"{name:<6} {100*sum(s[name]['ret'] for s in S)/len(S):>+10.1f}% {100*m:>+10.1f}% {100*se:>6.1f} {up:>4}/{n:<3} {100*h1[0]:>+9.1f}% {100*h2[0]:>+10.1f}% "
          f"{100*via['fair']/len(S):>11.0f}% {100*via['stop']/len(S):>7.0f}% {100*via['end']/len(S):>9.0f}%")

print("\n2. DIFFERENCE FROM FAIR on the same signals (per dollar staked, by week)")
for name in POLICIES:
    if name == 'FAIR': continue
    m, se, up, n = weekly([(s['week'], s[name]['ret'] - s['FAIR']['ret']) for s in S])
    print(f"{name:<6} {100*m:>+7.1f}% (se {100*se:.1f}, t {m/se if se else float('nan'):+.1f}), better in {up}/{n} weeks")

print("\n3. WHAT THE STOPS DID. Loss is the share of the stake lost on positions whose stop triggered")
print(f"{'policy':<6} {'triggered':>9} {'FAIR would have profited':>24} {'never filled':>12} {'median loss':>11} {'p90':>6} {'p95':>6} {'worst':>6} {'risk per $':>10}")
risk = {'HOLD': 1.0, 'FAIR': 1.0}
for name in POLICIES[2:]:
    trig = [s for s in S if s[name]['trig'] is not None]
    loss = [-s[name]['ret'] for s in trig]
    p95 = pct(loss, 95)
    risk[name] = min(1.0, max(STOPS[name], p95)) if name in STOPS else min(1.0, p95)
    print(f"{name:<6} {100*len(trig)/len(S):>8.0f}% {100*sum(s['FAIR']['ret'] > 0 for s in trig)/max(len(trig), 1):>23.0f}% "
          f"{100*sum(s[name]['via'] == 'end' for s in trig)/max(len(trig), 1):>11.0f}% {100*pct(loss, 50):>10.0f}% {100*pct(loss, 90):>5.0f}% {100*p95:>5.0f}% "
          f"{100*max(loss, default=float('nan')):>5.0f}% {risk[name]:>10.2f}")
print("   gap allowance = p95 less the stop's own share: " + ", ".join(f"{n} {100*max(0.0, risk[n]-STOPS[n]):.0f}%" for n in STOPS))
print("\n   by side and price of the token bought (triggered share, median and p95 loss)")
for side, label in ((1, 'YES'), (-1, 'NO')):
    for lo, hi in BUCKETS:
        sel = [s for s in S if s['side'] == side and lo <= s['q'] < hi]
        if len(sel) < 20: continue
        cells = []
        for name in STOPS:
            loss = [-s[name]['ret'] for s in sel if s[name]['trig'] is not None]
            cells.append(f"{name} {100*len(loss)/len(sel):>3.0f}% / {100*pct(loss, 50):>3.0f}% / {100*pct(loss, 95):>3.0f}%")
        fairret = sum(s['FAIR']['ret'] for s in sel) / len(sel)
        print(f"   {label:<3} {lo:.2f}-{min(hi, 0.97):.2f}  n {len(sel):>5}  FAIR {100*fairret:>+6.1f}%   " + "   ".join(cells))

print("\n4. RETURN PER DOLLAR OF RISK (weekly mean / risk per dollar staked)")
print(f"{'policy':<6} {'risk per $':>10} {'all weeks':>10} {'first half':>10} {'second half':>11}")
per_risk = {}
for name in POLICIES:
    per_risk[name] = tuple(v / risk[name] for v in mean_ret[name])
    print(f"{name:<6} {risk[name]:>10.2f} {100*per_risk[name][0]:>+9.1f}% {100*per_risk[name][1]:>+9.1f}% {100*per_risk[name][2]:>+10.1f}%")
passing = [n for n in STOPS if all(a > b for a, b in zip(per_risk[n], per_risk['FAIR']))]
chosen = max(passing, key=lambda n: per_risk[n][0]) if passing else None
print(f"   the rule: {'the stop for paper is ' + chosen if chosen else 'no price stop beats FAIR over all weeks and in both halves: failed'}")

print("\n5. BOOK CHECK: $1,000, signals in time order, at most two a market")
book_stop = chosen or max(STOPS, key=lambda n: per_risk[n][0])


def book(name, stake, allow):
    """Take signals in time order while `allow(open positions, signal, P&L so far)` says so; P&L is booked when a position ends."""
    held, curve, pnl, taken, area, last = [], [], 0.0, 0, 0.0, None

    def advance(to):
        nonlocal area, last
        if last is not None: area += len(held) * stake * (to - last)
        last = to

    def release(until):
        nonlocal pnl
        for h in sorted((h for h in held if h[name]['ts'] <= until), key=lambda h: h[name]['ts']):
            advance(h[name]['ts']); held.remove(h)
            pnl += stake * h[name]['ret']; curve.append((h[name]['ts'], pnl))

    first_ts = min(s['ts'] for s in S)
    for s in sorted(S, key=lambda s: s['ts']):
        release(s['ts'])
        if sum(h['cid'] == s['cid'] for h in held) >= 2 or not allow(held, s, pnl): continue
        advance(s['ts']); held.append(s); taken += 1
    release(float('inf'))
    peak = worst = low = 0.0
    for _, v in curve:
        peak = max(peak, v); worst = max(worst, peak - v); low = min(low, v)
    first = next((v for t, v in reversed(curve) if t < cut * WEEK), 0.0)
    return taken, area / (last - first_ts), pnl, worst, first, pnl - first, low


rho = risk[book_stop]
runs = (("opt1's rules, exit FAIR", 'FAIR', 20.0, lambda held, s, pnl: 20.0 * (len(held) + 1) <= 300 and 20.0 * (sum(h['bear'] == s['bear'] for h in held) + 1) <= 150),
        (f"risk budget, exit {book_stop}", book_stop, 10.0 / rho, lambda held, s, pnl: 10.0 * (len(held) + 1) <= 160))
print(f"{'book':<28} {'stake':>7} {'taken':>6} {'avg deployed':>12} {'profit':>9} {'worst fall':>10} {'first half':>10} {'second half':>11}")
for label, name, stake, allow in runs:
    taken, deployed, pnl, worst, a, b, _ = book(name, stake, allow)
    print(f"{label:<28} {stake:>7.2f} {taken:>6} {deployed:>12.0f} {pnl:>+9.0f} {worst:>10.0f} {a:>+10.0f} {b:>+11.0f}")
print(f"   (risk per dollar staked for {book_stop}: {rho:.2f}; realised P&L only, positions are not marked while open)")

print("\n6. STAKES THAT SCALE WITH EDGE: return per dollar under FAIR by the edge at entry")
cells = []
for lo, hi in ((0.05, 0.08), (0.08, 0.12), (0.12, 9)):
    sel = [(s['week'], s['FAIR']['ret']) for s in S if lo < s['edge'] <= hi]
    w = weekly(sel)
    cells.append((w[0], w[1]) if w else (float('nan'), float('nan')))
    print(f"   edge {lo:.2f} to {hi if hi < 9 else 'up':<4}: signals {len(sel):>5}, weekly mean {100*cells[-1][0]:>+6.1f}% (se {100*cells[-1][1]:.1f})")
rising = cells[0][0] < cells[1][0] < cells[2][0]
gap, se = cells[2][0] - cells[0][0], math.hypot(cells[2][1], cells[0][1])
print(f"   top less bottom {100*gap:+.1f}% (t {gap/se:+.1f}); rising from each bucket to the next: {'yes' if rising else 'no'}. "
      f"Edge-scaled stakes {'adopted' if rising and gap / se >= 2 else 'not adopted'}.")

print("\n7. ADDED AFTER THE RESULTS, not in the plan: the book under the paper runner's rule (pmarb/risk.py)")
print("   Risk open plus what has been lost since the start may not pass $160; $10 of risk a signal; no direction cap.")
print(f"{'book':<28} {'risk per $':>10} {'stake':>7} {'taken':>6} {'avg deployed':>12} {'profit':>9} {'worst fall':>10} {'lowest':>8} {'first half':>10} {'second half':>11}")
for label, name, r_ in (("no stop, exit FAIR", 'FAIR', 1.0), *((f"stop {n_}", n_, risk[n_]) for n_ in STOPS)):
    taken, deployed, pnl, worst, a, b, low = book(name, 10.0 / r_, lambda held, s, pnl: 10.0 * (len(held) + 1) <= min(160.0, 160.0 + pnl))
    print(f"{label:<28} {r_:>10.2f} {10.0 / r_:>7.2f} {taken:>6} {deployed:>12.0f} {pnl:>+9.0f} {worst:>10.0f} {low:>+8.0f} {a:>+10.0f} {b:>+11.0f}")
print("   'lowest' is the realised P&L at its lowest against the start. Positions are booked when they end, not marked")
print("   while open, as in the runner's rule.")
print("   The options kind as the live runner bounds it: $20 a signal, open cost at most $200 plus the P&L so far (the cash floor).")
for label, allow in (("opt1: $300, $150 one way", lambda held, s, pnl: 20.0 * (len(held) + 1) <= min(300.0, 200.0 + pnl) and 20.0 * (sum(h['bear'] == s['bear'] for h in held) + 1) <= 150),
                     ("retuned: $500, no one-way cap", lambda held, s, pnl: 20.0 * (len(held) + 1) <= min(500.0, 200.0 + pnl))):
    taken, deployed, pnl, worst, a, b, low = book('FAIR', 20.0, allow)
    print(f"{label:<28} {1.0:>10.2f} {20.0:>7.2f} {taken:>6} {deployed:>12.0f} {pnl:>+9.0f} {worst:>10.0f} {low:>+8.0f} {a:>+10.0f} {b:>+11.0f}")
