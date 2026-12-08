"""Screen: rest a buy order on Up and on Down in each 5-minute Bitcoin market and hold what fills to resolution.
A bid fills when a taker trade prints below it ('through') or at it ('touch'); a taker's buy of one side at y
is a sale of the other at 1 - y. Usage: updown_report.py DIR (the output directory of updown_pull.py)"""
import sys, json, glob, math, statistics as st
D = [json.load(open(f)) for f in sorted(glob.glob(sys.argv[1] + "/*.json"))]
D = [d for d in D if d["trades"]]
def upterms(d):
    """(seconds from the start, Up price, +1 taker bought Up or -1 sold it, shares)"""
    return sorted((ts - d["t"], px if oi == 0 else 1 - px, (1 if side == "BUY" else -1) * (1 if oi == 0 else -1), sz) for ts, oi, side, px, sz in d["trades"])
T = [(d, upterms(d)) for d in D]
def stat(v):
    n = len(v); m = sum(v) / n; se = math.sqrt(sum((x - m) ** 2 for x in v) / (n - 1) / n)
    return m, se, m / se if se else 0.0
def run(p, strict, t_from, t_to, label):
    pnl, both, win_only, lose_only = [], 0, 0, 0
    for d, u in T:
        lo = [9.0, 9.0]  # lowest price takers sold Up, and Down, while the bids rested
        for t, x, dr, z in u:
            if t_from <= t < t_to and dr == -1: lo[0] = min(lo[0], x)
            if t_from <= t < t_to and dr == 1: lo[1] = min(lo[1], 1 - x)
        w = 0 if d["up_won"] else 1
        f = [(lo[k] < p - 1e-9) if strict else (lo[k] <= p + 1e-9) for k in (0, 1)]
        pnl.append(sum((1.0 if k == w else 0.0) - p for k in (0, 1) if f[k]))
        both += f[0] and f[1]; win_only += f[w] and not f[1 - w]; lose_only += f[1 - w] and not f[w]
    n = len(T); m, se, t = stat(pnl); h = n // 2; reb = 0.2 * 0.05 * p * (1 - p) * (2 * both + win_only + lose_only) / n
    print(f"   {label:<27} bid {p:.2f} {'through' if strict else 'touch  '} | both {both/n:5.1%}  winner only {win_only/n:5.1%}  loser only {lose_only/n:5.1%}"
          f" | a market {m*100:+6.2f}c (se {se*100:.2f}, t {t:+5.1f})  halves {stat(pnl[:h])[0]*100:+.2f}c / {stat(pnl[h:])[0]*100:+.2f}c | with the whole rebate {100*(m+reb):+.2f}c")
days = (D[-1]["t"] - D[0]["t"] + 300) / 86400
print(f"{len(D)} markets over {days * 24:.0f} hours; Up won {sum(d['up_won'] for d in D)/len(D):.1%}; {sum(len(d['trades']) for d in D):,} taker trades; listed volume ${sum(d['volume'] for d in D)/days:,.0f} a day")
pre = sorted(st.median(x[1] for x in u if -60 <= x[0] < 0) for d, u in T if any(-60 <= x[0] < 0 for x in u))
print("Up price in the minute before the start, 5% / median / 95%:", [round(pre[int(len(pre) * q)], 3) for q in (0.05, 0.5, 0.95)])

print("\n1. THE RULE: one share bid on each side, held to resolution. Cents a market, before any rebate. 'Both' locks in 1 - 2 x bid.")
for p in (0.49, 0.47, 0.45, 0.40, 0.35, 0.30, 0.20, 0.10): run(p, True, 0, 300, "from the start")
for p in (0.45, 0.40, 0.30): run(p, False, 0, 300, "from the start")
for p in (0.45, 0.40, 0.30): run(p, True, -3600, 300, "resting since listing")
for p in (0.45, 0.40, 0.30): run(p, True, 0, 240, "cancelled a minute early")
for p in (0.45, 0.40, 0.30): run(p, True, 0, 150, "cancelled at half time")

print("\n2. WHY: the first print below a resting bid, the price soon after, and how often that side then won")
for p in (0.45, 0.40, 0.30, 0.20):
    rows = []
    for d, u in T:
        for k in (0, 1):
            seq = [(t, x if k == 0 else 1 - x) for t, x, dr, z in u if 0 <= t < 300]
            hit = next((i for i, (t, x) in enumerate(seq) if x < p - 1e-9), None)
            if hit is None: continue
            t0 = seq[hit][0]; after = [x for t, x in seq if t0 + 5 <= t < t0 + 15]
            rows.append((t0, seq[hit][1], st.median(after) if after else None, d["up_won"] if k == 0 else not d["up_won"]))
    aft = [r[2] for r in rows if r[2] is not None]
    print(f"   bid {p:.2f}: {len(rows)} fills, median second {st.median(r[0] for r in rows):.0f}, first print {st.mean(r[1] for r in rows):.3f}, 5 to 15 seconds later {st.mean(aft):.3f}, won {sum(r[3] for r in rows)/len(rows):.3f}")

print("\n3. IS THE TAPE CALIBRATED: taker trades in the window by the price paid for the side bought, weighted by shares, errors by market")
for lo, hi in ((0.02, 0.1), (0.1, 0.2), (0.2, 0.3), (0.3, 0.4), (0.4, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 0.98)):
    per = []
    for d, u in T:
        s = c = w = 0.0
        for t, x, dr, z in u:
            p = x if dr == 1 else 1 - x
            if 0 <= t < 300 and lo <= p < hi: s += z; c += z * p; w += z * (d["up_won"] if dr == 1 else not d["up_won"])
        if s: per.append((s, c, w))
    S = sum(a for a, b, c in per); m = sum(c - b for a, b, c in per) / S; se = math.sqrt(sum((c - b - m * a) ** 2 for a, b, c in per)) / S
    print(f"   {lo:.2f}-{hi:.2f}: paid {sum(b for a, b, c in per)/S:.3f}  won {sum(c for a, b, c in per)/S:.3f}  taker's edge before the fee {100*m:+.2f}c (se {100*se:.2f})  shares {S:,.0f}")
