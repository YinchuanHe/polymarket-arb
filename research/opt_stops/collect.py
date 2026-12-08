"""The markets of trial 13 again, without their hourly price paths, which trial 28 does not use.

Same events, same filter and same fields as research/crypto_targets/collect.py, and the same hourly Bitcoin
and volatility-index files. Writes WORK/markets.jsonl, WORK/btc.json and WORK/dvol.json. Then run
research/crypto_targets/collect_trades.py WORK for the trades and minute bars.
"""
import sys, os, json, time, re
from datetime import datetime, timedelta, timezone
import requests
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.api import _when
W = sys.argv[1]; os.makedirs(W, exist_ok=True)
ses = requests.Session(); ses.headers['User-Agent'] = 'pmarb-scanner/0.1'
def get(url, params=None, tries=5):
    for a in range(tries):
        try:
            r = ses.get(url, params=params, timeout=30)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1.5 + a)
    return None
D0, D1 = datetime(2026, 6, 1, tzinfo=timezone.utc), datetime(2026, 12, 1, tzinfo=timezone.utc)
MONTH = 'january february march april may june july august september october november december'.split()
if not os.path.exists(f'{W}/btc.json'):
    btc = {}; t = D0 - timedelta(days=2)
    while t < D1 + timedelta(days=1):
        rows = get('https://api.exchange.coinbase.com/products/BTC-USD/candles', {'granularity': 3600, 'start': t.isoformat(), 'end': (t + timedelta(hours=299)).isoformat()}) or []
        for ts, lo, hi, op, cl, vol in rows: btc[int(ts)] = (lo, hi, op, cl)
        t += timedelta(hours=300); time.sleep(0.25)
    json.dump(sorted((k, *v) for k, v in btc.items()), open(f'{W}/btc.json', 'w')); print('btc hours', len(btc), flush=True)
if not os.path.exists(f'{W}/dvol.json'):
    dv = {}; end = int((D1 + timedelta(days=1)).timestamp() * 1000); start = int((D0 - timedelta(days=2)).timestamp() * 1000)
    while end > start:
        j = get('https://www.deribit.com/api/v2/public/get_volatility_index_data', {'currency': 'BTC', 'start_timestamp': start, 'end_timestamp': end, 'resolution': 3600})
        data = (j or {}).get('result', {}).get('data') or []
        if not data: break
        for ts, o, h, l, c in data: dv[int(ts // 1000)] = c
        new_end = min(int(x[0]) for x in data) - 1
        if new_end >= end: break
        end = new_end; time.sleep(0.25)
    json.dump(sorted(dv.items()), open(f'{W}/dvol.json', 'w')); print('dvol hours', len(dv), flush=True)
slugs = [('month', f'what-price-will-bitcoin-hit-in-{MONTH[m - 1]}-2026') for m in range(6, 12)]
d = D0
while d < D1:
    e = d + timedelta(days=6)
    a, b = MONTH[d.month - 1], MONTH[e.month - 1]
    slugs.append(('week', f'what-price-will-bitcoin-hit-{a}-{d.day}-{e.day}-2026' if a == b else f'what-price-will-bitcoin-hit-{a}-{d.day}-{b}-{e.day}-2026'))
    d += timedelta(days=7)
d = D0 + timedelta(days=7)
while d < D1:
    slugs.append(('above', f'bitcoin-above-on-{MONTH[d.month - 1]}-{d.day}-2026')); d += timedelta(days=1)
out, missing = [], []
for fam, slug in slugs:
    r = get('https://gamma-api.polymarket.com/events', {'slug': slug})
    if not r: missing.append(slug); continue
    for m in r[0].get('markets') or []:
        title = m.get('groupItemTitle') or ''
        num = re.search(r'[\d,]+', title)
        try:
            prices = json.loads(m.get('outcomePrices') or '[]'); toks = json.loads(m.get('clobTokenIds') or '[]')
            start, end = _when(m['startDate'][:19] + 'Z'), _when(m['endDate'])
            closed = _when(m['closedTime']) if m.get('closedTime') else None
        except Exception: continue
        if not num or len(toks) != 2 or not m.get('closed') or sorted(float(x) for x in prices) != [0.0, 1.0]: continue
        direction = 'up' if '↑' in title else 'down' if '↓' in title else 'above'
        out.append(dict(cid=m['conditionId'], fam=fam, event=slug, k=float(num.group().replace(',', '')), dir=direction, start=int(start.timestamp()), end=int(end.timestamp()),
                        closed=int(closed.timestamp()) if closed else None, yes=toks[0], won=float(prices[0]), fee=float((m.get('feeSchedule') or {}).get('rate') or 0) if m.get('feesEnabled') else 0.0,
                        volume=float(m.get('volumeNum') or 0)))
with open(f'{W}/markets.jsonl', 'w') as f:
    for j in out: f.write(json.dumps(j) + '\n')
print('events', len(slugs), 'missing', len(missing), missing[:6], 'markets', len(out), flush=True)
