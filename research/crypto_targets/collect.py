"""Bitcoin target-price markets on Polymarket, June to November 2026, with hourly price paths,
plus hourly BTC-USD (Coinbase) and Deribit's implied volatility index (DVOL).

Families: 'above' = "price above K at noon ET on a date" (daily), 'week' and 'month' = "touches K at any
time during the week / month". Writes WORK/markets.jsonl, WORK/btc.json, WORK/dvol.json. Re-runnable.
"""
import sys, os, json, time, re
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import requests
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.paper import _when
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
# --- BTC hourly candles and DVOL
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
# --- events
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
path = f'{W}/markets.jsonl'
done = {json.loads(l)['cid'] for l in open(path)} if os.path.exists(path) else set()
jobs = []; missing = []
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
        if not num or len(toks) != 2 or not m.get('closed') or sorted(float(x) for x in prices) != [0.0, 1.0] or m['conditionId'] in done: continue
        direction = 'up' if '↑' in title else 'down' if '↓' in title else 'above'
        jobs.append(dict(cid=m['conditionId'], fam=fam, event=slug, k=float(num.group().replace(',', '')), dir=direction, start=int(start.timestamp()), end=int(end.timestamp()),
                         closed=int(closed.timestamp()) if closed else None, yes=toks[0], won=float(prices[0]), fee=float((m.get('feeSchedule') or {}).get('rate') or 0) if m.get('feesEnabled') else 0.0,
                         volume=float(m.get('volumeNum') or 0)))
print('events', len(slugs), 'missing', len(missing), missing[:6], 'markets to fetch', len(jobs), flush=True)
def hist(j):
    r = get('https://clob.polymarket.com/prices-history', {'market': j['yes'], 'startTs': j['start'], 'endTs': (j['closed'] or j['end']) + 3600, 'fidelity': 60})
    j['path'] = sorted((int(x['t']), float(x['p'])) for x in ((r or {}).get('history') or []))
    return j
n = 0
with open(path, 'a') as f, ThreadPoolExecutor(4) as ex:
    for j in ex.map(hist, jobs):
        f.write(json.dumps(j) + '\n'); n += 1
        if n % 500 == 0: f.flush(); print('fetched', n, flush=True)
print('done', n, flush=True)
