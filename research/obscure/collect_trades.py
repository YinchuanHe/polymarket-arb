"""Every executed trade (up to 4,000 a market) of the markets listed by collect.py.

Usage: collect_trades.py WORK
Non-programmatic markets first (not weather, crypto prices or sports), then one in five of the rest.
Appends to WORK/trades.jsonl: cid plus [(ts, YES price, taker direction in YES terms, shares)]. Re-runnable.
"""
import sys, json, zlib
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.api import Api
from pmarb.markout import normalize
W = sys.argv[1]
rows = [json.loads(l) for l in open(f'{W}/markets.jsonl')]
import os
done = {json.loads(l)['cid'] for l in open(f'{W}/trades.jsonl')} if os.path.exists(f'{W}/trades.jsonl') else set()
PROGRAMMATIC = ('weather', 'crypto', 'finance_prices')
first = [r for r in rows if not r['sports'] and not r['cat'].startswith(PROGRAMMATIC)]
rest = [r for r in rows if (r['sports'] or r['cat'].startswith(PROGRAMMATIC)) and zlib.crc32(r['cid'].encode()) % 5 == 0]
todo = [r for r in first + rest if r['cid'] not in done]
print('event-type markets', len(first), 'sampled others', len(rest), 'to fetch', len(todo), flush=True)
def pull(r):
    api = Api(pause=0.0)
    try: raw = api.taker_trades(r['cid'], 0, max_pages=4)
    except Exception: return r['cid'], None
    return r['cid'], [(t, round(p, 4), d, round(sh, 2)) for t, p, d, sh, _ in normalize(raw)]
k = 0
with open(f'{W}/trades.jsonl', 'a') as f, ThreadPoolExecutor(8) as ex:
    for cid, tr in ex.map(pull, todo):
        if tr is not None: f.write(json.dumps({'cid': cid, 'trades': tr}) + '\n')
        k += 1
        if k % 1000 == 0: f.flush(); print('fetched', k, flush=True)
print('done', k, flush=True)
