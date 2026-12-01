"""Executed trades for the Bitcoin target-price markets, and BTC-USD minute closes (Coinbase).
Writes WORK/trades.jsonl (one line per market) and WORK/btc_min.json. Re-runnable."""
import sys, os, json, time
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import requests
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.api import Api
from pmarb.markout import normalize
W = sys.argv[1]
rows = [json.loads(l) for l in open(f'{W}/markets.jsonl')]
if not os.path.exists(f'{W}/btc_min.json'):
    D0, D1 = datetime(2026, 5, 31, tzinfo=timezone.utc), datetime(2026, 12, 2, tzinfo=timezone.utc)
    starts = []; t = D0
    while t < D1: starts.append(t); t += timedelta(minutes=300)
    def chunk(t):
        for a in range(6):
            try:
                r = requests.get('https://api.exchange.coinbase.com/products/BTC-USD/candles', params={'granularity': 60, 'start': t.isoformat(), 'end': (t + timedelta(minutes=299)).isoformat()},
                                 headers={'User-Agent': 'pmarb-scanner/0.1'}, timeout=30)
                if r.status_code == 200: return r.json()
            except Exception: pass
            time.sleep(1 + a)
        return []
    out = {}
    with ThreadPoolExecutor(3) as ex:
        for i, rows_ in enumerate(ex.map(chunk, starts)):
            for ts, lo, hi, op, cl, vol in rows_: out[int(ts)] = (lo, hi, cl)
            if i % 200 == 0: print('btc chunks', i, 'of', len(starts), flush=True)
    json.dump(sorted((k, *v) for k, v in out.items()), open(f'{W}/btc_min.json', 'w')); print('btc minutes', len(out), flush=True)
path = f'{W}/trades.jsonl'
done = {json.loads(l)['cid'] for l in open(path)} if os.path.exists(path) else set()
def pull(r):
    api = Api(pause=0.05)
    try: raw = api.taker_trades(r['cid'], r['start'], max_pages=12)
    except Exception as e: return r['cid'], None
    return r['cid'], [(t, round(p, 4), d, round(sh, 2)) for t, p, d, sh, _ in normalize(raw)]
n = 0
with open(path, 'a') as f, ThreadPoolExecutor(4) as ex:
    for cid, tr in ex.map(pull, [r for r in rows if r['cid'] not in done]):
        if tr is not None: f.write(json.dumps({'cid': cid, 'trades': tr}) + '\n')
        n += 1
        if n % 400 == 0: f.flush(); print('markets', n, flush=True)
print('done', n, flush=True)
