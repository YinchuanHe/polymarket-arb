"""Scan threshold ladders for ordering violations.

In an event whose markets are the same question at different thresholds ("above 58k", "above 60k", ...),
probabilities must be ordered. If the harder market's bid is above the easier market's ask, buying YES on
the easier one and NO on the harder one costs less than $1 and always pays at least $1.
Screen on Gamma's quoted best prices, then confirm on live books net of taker fees.
"""
import sys, json, re
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.api import Api, token_ids
from pmarb.arb import taker_fee_fn
api = Api(pause=0.02)
NUM = re.compile(r'(-?\d[\d,]*\.?\d*)\s*([kKmMbB]?)')
def threshold(m):
    t = m.get('groupItemTitle') or ''
    x = NUM.search(t.replace('$', ''))
    if not x: return None
    try: v = float(x.group(1).replace(',', ''))
    except ValueError: return None
    return v * {'k': 1e3, 'm': 1e6, 'b': 1e9}.get(x.group(2).lower(), 1)
def rank(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i]); r = [0] * len(xs)
    for k, i in enumerate(order): r[i] = k
    return r
def spearman(a, b):
    ra, rb = rank(a), rank(b); n = len(a); ma = (n - 1) / 2
    num = sum((x - ma) * (y - ma) for x, y in zip(ra, rb)); den = sum((x - ma) ** 2 for x in ra)
    return num / den if den else 0
n_events = n_ladders = 0; cands = []
for ev in api.active_events():
    n_events += 1
    if ev.get('negRisk'): continue  # mutually exclusive buckets, not a cumulative ladder
    rows = []
    for m in ev.get('markets') or []:
        if not m.get('acceptingOrders') or m.get('closed') or not token_ids(m): continue
        th = threshold(m)
        try: bid, ask = float(m['bestBid']), float(m['bestAsk'])
        except (KeyError, TypeError, ValueError): continue
        if th is None or not 0 < bid < ask < 1: continue
        rows.append((th, bid, ask, m))
    if len(rows) < 3 or len({r[0] for r in rows}) != len(rows): continue
    # markets of one event can still differ in kind (e.g. "reach" and "dip"); keep one kind by title prefix
    kinds = {}
    for r in rows:
        key = re.sub(r'[\d,.$kKmMbB%\s]+', '#', r[3].get('groupItemTitle') or '').strip()
        kinds.setdefault(key, []).append(r)
    for key, rs in kinds.items():
        if len(rs) < 3: continue
        rs.sort(key=lambda r: r[0])
        rho = spearman([r[0] for r in rs], [(r[1] + r[2]) / 2 for r in rs])
        if abs(rho) < 0.8: continue
        n_ladders += 1
        seq = rs if rho < 0 else rs[::-1]  # easiest (highest probability) first
        for i in range(len(seq)):
            for j in range(i + 1, len(seq)):
                easy, hard = seq[i], seq[j]
                if hard[1] > easy[2] + 1e-9:  # harder market's bid above easier market's ask
                    cands.append((hard[1] - easy[2], ev, easy, hard))
print(f'events {n_events}, ladders checked {n_ladders}, quoted violations {len(cands)}')
cands.sort(key=lambda c: -c[0])
total = 0.0
for gap, ev, easy, hard in cands[:40]:
    te, th = token_ids(easy[3])[0], token_ids(hard[3])[0]
    books = api.books([te, th])
    if te not in books or th not in books or not books[te]['asks'] or not books[th]['bids']: continue
    fe = taker_fee_fn(easy[3].get('feeSchedule'), easy[3].get('feesEnabled')); fh = taker_fee_fn(hard[3].get('feeSchedule'), hard[3].get('feesEnabled'))
    asks, bids = list(books[te]['asks']), list(books[th]['bids'])
    # walk depth: buy YES easy at ask a, buy NO hard at 1-b (i.e. sell YES hard into bid b)
    i = j = 0; profit = shares = 0.0; ra, rb = asks[0][1], bids[0][1]
    while i < len(asks) and j < len(bids):
        a, b = asks[i][0], bids[j][0]
        edge = b - a - fe(a) - fh(b)
        if edge <= 0: break
        q = min(ra, rb); profit += q * edge; shares += q; ra -= q; rb -= q
        if ra <= 1e-9:
            i += 1; ra = asks[i][1] if i < len(asks) else 0
        if rb <= 1e-9:
            j += 1; rb = bids[j][1] if j < len(bids) else 0
    total += profit
    print(f"quoted gap {100*gap:5.1f}c  live: easy ask {asks[0][0]:.3f} x{asks[0][1]:.0f}  hard bid {bids[0][0]:.3f} x{bids[0][1]:.0f}  -> ${profit:7.2f} on {shares:.0f} sh | {ev.get('slug','')[:38]} | easy '{easy[3].get('groupItemTitle')}' hard '{hard[3].get('groupItemTitle')}'")
print(f'total live profit after fees across confirmed candidates: ${total:.2f}')
