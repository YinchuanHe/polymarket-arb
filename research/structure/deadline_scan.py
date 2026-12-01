"""Deadline ladders: "X by March 31", "X by June 30", ... An earlier deadline can never be more likely
than a later one. If the earlier market's bid is above the later market's ask, buying YES on the later
and NO on the earlier costs less than $1 and always pays at least $1. Screen on quoted prices, confirm on books."""
import sys, re, json
from datetime import datetime
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.api import Api, token_ids
from pmarb.arb import taker_fee_fn
api = Api(pause=0.02)
MONTHS = {m: i + 1 for i, m in enumerate('january february march april may june july august september october november december'.split())}
DATE = re.compile(r'\b(' + '|'.join(MONTHS) + r')\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?', re.I)
def deadline(m):
    """(date, the question with the date removed) for a 'by/before <date>' market, else None."""
    q = m.get('question') or ''
    if not re.search(r'\b(by|before)\b', q, re.I): return None
    hits = DATE.findall(q)
    if len(hits) != 1: return None
    mon, day, year = hits[0]
    try:
        if year:
            d = datetime(int(year), MONTHS[mon.lower()], int(day))
        else:  # no year in the text: the deadline is the last such date on or just before the market's end date
            end = datetime.strptime((m.get('endDate') or '')[:10], '%Y-%m-%d')
            d = datetime(end.year, MONTHS[mon.lower()], int(day))
            if (d - end).days > 3: d = datetime(end.year - 1, MONTHS[mon.lower()], int(day))
    except ValueError: return None
    return d, re.sub(r'\s+', ' ', DATE.sub('#', q)).strip().lower()
n_events = n_ladders = n_pairs = 0; cands = []; gaps = []
for ev in api.active_events():
    n_events += 1
    groups = {}
    for m in ev.get('markets') or []:
        if not m.get('acceptingOrders') or m.get('closed') or not token_ids(m): continue
        dl = deadline(m)
        try: bid, ask = float(m['bestBid']), float(m['bestAsk'])
        except (KeyError, TypeError, ValueError): continue
        if not dl or not 0 < bid < ask < 1: continue
        groups.setdefault(dl[1], []).append((dl[0], bid, ask, m))
    for key, rs in groups.items():
        if len(rs) < 2 or len({r[0] for r in rs}) != len(rs): continue
        rs.sort(key=lambda r: r[0]); n_ladders += 1
        for i in range(len(rs)):
            for j in range(i + 1, len(rs)):
                early, late = rs[i], rs[j]; n_pairs += 1
                gaps.append(early[1] - late[2])
                if early[1] > late[2] + 1e-9: cands.append((early[1] - late[2], ev, early, late))
print(f'events {n_events}, deadline ladders {n_ladders}, pairs {n_pairs}, quoted violations {len(cands)}')
gaps.sort(); print('closest pairs (earlier bid minus later ask, cents):', [round(100 * g, 1) for g in gaps[-8:]])
total = 0.0
for gap, ev, early, late in sorted(cands, key=lambda c: -c[0])[:30]:
    te, tl = token_ids(early[3])[0], token_ids(late[3])[0]
    books = api.books([te, tl])
    if te not in books or tl not in books or not books[te]['bids'] or not books[tl]['asks']: continue
    fe = taker_fee_fn(early[3].get('feeSchedule'), early[3].get('feesEnabled')); fl = taker_fee_fn(late[3].get('feeSchedule'), late[3].get('feesEnabled'))
    bids, asks = list(books[te]['bids']), list(books[tl]['asks'])
    i = j = 0; profit = shares = 0.0; rb, ra = bids[0][1], asks[0][1]
    while i < len(bids) and j < len(asks):
        b, a = bids[i][0], asks[j][0]; edge = b - a - fe(b) - fl(a)
        if edge <= 0: break
        q = min(rb, ra); profit += q * edge; shares += q; rb -= q; ra -= q
        if rb <= 1e-9:
            i += 1; rb = bids[i][1] if i < len(bids) else 0
        if ra <= 1e-9:
            j += 1; ra = asks[j][1] if j < len(asks) else 0
    total += profit
    print(f"quoted gap {100*gap:5.1f}c | live: earlier bid {bids[0][0]:.3f} x{bids[0][1]:.0f}, later ask {asks[0][0]:.3f} x{asks[0][1]:.0f} -> ${profit:7.2f} on {shares:.0f} sh | {early[0]:%b %d %Y} vs {late[0]:%b %d %Y} | {(early[3].get('question') or '')[:70]}")
print(f'total live profit after fees: ${total:.2f}')
