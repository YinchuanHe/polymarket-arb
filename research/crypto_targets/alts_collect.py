"""Trial 21 data: closed Solana and XRP target markets (June to November 2026), their taker trades, minute prices
of each coin, hourly ETH prices and Deribit's ETH volatility index. Usage: alts_collect.py WORKDIR. Re-runnable."""
import sys, os, json, time, re
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import requests
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))
from pmarb.api import Api
from pmarb.markout import normalize
from pmarb.paper import _when
W = sys.argv[1]; os.makedirs(W, exist_ok=True)
COINS = {'solana': 'SOL-USD', 'xrp': 'XRP-USD'}
D0, D1 = datetime(2026, 6, 1, tzinfo=timezone.utc), datetime(2026, 12, 1, tzinfo=timezone.utc)
MONTH = 'january february march april may june july august september october november december'.split()
def get(url, params=None):
    for a in range(6):
        try:
            r = requests.get(url, params=params, headers={'User-Agent': 'pmarb-scanner/0.1'}, timeout=30)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + a)
    return None
def candles(product, gran, start, end, cols):
    step = timedelta(seconds=gran * 300); starts = []; t = start
    while t < end: starts.append(t); t += step
    def chunk(t): return get(f'https://api.exchange.coinbase.com/products/{product}/candles', {'granularity': gran, 'start': t.isoformat(), 'end': (t + step - timedelta(seconds=gran)).isoformat()}) or []
    out = {}
    with ThreadPoolExecutor(3) as ex:
        for rows in ex.map(chunk, starts):
            for ts, lo, hi, op, cl, vol in rows: out[int(ts)] = [(lo, hi, op, cl)[i] for i in cols]
    return sorted((k, *v) for k, v in out.items())
for product in list(COINS.values()):
    p = f'{W}/{product}_min.json'
    if not os.path.exists(p): json.dump(candles(product, 60, D0 - timedelta(days=1), D1 + timedelta(days=1), (0, 1, 3)), open(p, 'w')); print(product, 'minutes done', flush=True)
for product in list(COINS.values()) + ['ETH-USD']:
    p = f'{W}/{product}_hour.json'
    if not os.path.exists(p): json.dump(candles(product, 3600, D0 - timedelta(days=40), D1 + timedelta(days=1), (3,)), open(p, 'w')); print(product, 'hours done', flush=True)
if not os.path.exists(f'{W}/dvol_eth.json'):
    dv = {}; end = int((D1 + timedelta(days=1)).timestamp() * 1000); start = int((D0 - timedelta(days=2)).timestamp() * 1000)
    while end > start:
        data = ((get('https://www.deribit.com/api/v2/public/get_volatility_index_data', {'currency': 'ETH', 'start_timestamp': start, 'end_timestamp': end, 'resolution': 3600}) or {}).get('result') or {}).get('data') or []
        if not data: break
        for ts, o, h, l, c in data: dv[int(ts // 1000)] = c
        new_end = min(int(x[0]) for x in data) - 1
        if new_end >= end: break
        end = new_end; time.sleep(0.25)
    json.dump(sorted(dv.items()), open(f'{W}/dvol_eth.json', 'w')); print('eth dvol hours', len(dv), flush=True)
slugs = []
for coin in COINS:
    slugs += [(coin, 'month', f'what-price-will-{coin}-hit-in-{MONTH[m - 1]}-2026') for m in range(6, 12)]
    d = D0
    while d < D1:
        e = d + timedelta(days=6); a, b = MONTH[d.month - 1], MONTH[e.month - 1]
        slugs.append((coin, 'week', f'what-price-will-{coin}-hit-{a}-{d.day}-{e.day}-2026' if a == b else f'what-price-will-{coin}-hit-{a}-{d.day}-{b}-{e.day}-2026')); d += timedelta(days=7)
    d = D0
    while d < D1: slugs.append((coin, 'above', f'{coin}-above-on-{MONTH[d.month - 1]}-{d.day}-2026')); d += timedelta(days=1)
path = f'{W}/markets.jsonl'
if not os.path.exists(path):
    rows, missing = [], []
    for coin, fam, slug in slugs:
        r = get('https://gamma-api.polymarket.com/events', {'slug': slug})
        if not r: missing.append(slug); continue
        for m in r[0].get('markets') or []:
            title = m.get('groupItemTitle') or ''; num = re.search(r'[\d,]*\.?\d+', title.replace(',', ''))
            try:
                prices = json.loads(m.get('outcomePrices') or '[]'); toks = json.loads(m.get('clobTokenIds') or '[]')
                start, end = _when(m['startDate'][:19] + 'Z'), _when(m['endDate'])
            except Exception: continue
            if not num or len(toks) != 2 or not m.get('closed') or sorted(float(x) for x in prices) != [0.0, 1.0]: continue
            rows.append(dict(cid=m['conditionId'], coin=coin, fam=fam, event=slug, k=float(num.group()), dir='up' if '↑' in title else 'down' if '↓' in title else 'above', start=int(start.timestamp()), end=int(end.timestamp()),
                             won=float(prices[0]), fee=float((m.get('feeSchedule') or {}).get('rate') or 0) if m.get('feesEnabled') else 0.0, volume=float(m.get('volumeNum') or 0)))
    with open(path, 'w') as f:
        for r in rows: f.write(json.dumps(r) + '\n')
    print('events asked', len(slugs), 'missing', len(missing), 'markets', len(rows), flush=True)
rows = [json.loads(l) for l in open(path)]
tp = f'{W}/trades.jsonl'; done = {json.loads(l)['cid'] for l in open(tp)} if os.path.exists(tp) else set()
def pull(r):
    try: raw = Api(pause=0.05).taker_trades(r['cid'], r['start'], max_pages=12)
    except Exception: return r['cid'], None
    return r['cid'], [(t, round(p, 4), d, round(sh, 2)) for t, p, d, sh, _ in normalize(raw)]
n = 0
with open(tp, 'a') as f, ThreadPoolExecutor(4) as ex:
    for cid, tr in ex.map(pull, [r for r in rows if r['cid'] not in done]):
        if tr is None: continue
        f.write(json.dumps({'cid': cid, 'trades': tr}) + '\n'); n += 1
        if n % 200 == 0: f.flush(); print('trades for', n, flush=True)
print('done', n, flush=True)
