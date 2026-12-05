"""Weather study, step 2: market prices of every bucket at two decision times before the observation day.
t12 = noon local time the day before, t0 = local midnight at the start of the observation day.
Writes wx/prices.json: token -> {t12: price, t0: price} (10-minute midpoints, last point at or before the time)."""
import sys, json, os, time
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
import requests
S = sys.argv[1]; first_date = sys.argv[2]
rows = json.load(open(f'{S}/events.json')); fc = json.load(open(f'{S}/forecasts.json'))
path = f'{S}/prices.json'
out = json.load(open(path)) if os.path.exists(path) else {}
jobs = []
for r in rows:
    if r['date'] < first_date or r['icao'] not in fc: continue
    y, m, d = map(int, r['date'].split('-'))
    t0 = int(datetime(y, m, d, tzinfo=timezone.utc).timestamp()) - fc[r['icao']]['offset']
    for b in r['buckets']:
        if b['tok'] not in out: jobs.append((b['tok'], t0))
print('tokens to fetch', len(jobs), flush=True)
def fetch(job):
    tok, t0 = job
    for attempt in range(4):
        try:
            r = requests.get('https://clob.polymarket.com/prices-history', params={'market': tok, 'startTs': t0 - 15 * 3600, 'endTs': t0 + 600, 'fidelity': 10}, timeout=20)
            if r.status_code == 429: time.sleep(2 + 2 * attempt); continue
            h = sorted((int(x['t']), float(x['p'])) for x in (r.json().get('history') or []))
            last = lambda t: next((p for ts, p in reversed(h) if ts <= t), None)
            return tok, {'t12': last(t0 - 12 * 3600), 't0': last(t0), 'n': len(h)}
        except Exception:
            time.sleep(1 + attempt)
    return tok, None
done = 0
with ThreadPoolExecutor(4) as ex:
    for tok, res in ex.map(fetch, jobs):
        if res is not None: out[tok] = res
        done += 1
        if done % 1000 == 0:
            json.dump(out, open(path, 'w')); print('fetched', done, flush=True)
json.dump(out, open(path, 'w')); print('done', len(out), flush=True)
