"""Collect price paths of recently resolved markets for the near-certain-outcome study.

For each of the last 28 days: closed binary markets with at least $50k volume whose end date
falls on that day, a random 110 of them (fixed seed), excluding the crypto up/down minute markets.
For each market: 10-minute midpoints of the YES token over the 7 days before it closed.
Writes one JSON line per market; safe to re-run (skips markets already written).
"""
import sys, json, random, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.api import Api, GAMMA, CLOB, token_ids
from pmarb.paper import _when, category

out = Path(sys.argv[1]); per_day = int(sys.argv[2]) if len(sys.argv) > 2 else 110; min_volume = float(sys.argv[3]) if len(sys.argv) > 3 else 50000
api = Api(pause=0.05); rng = random.Random(7)
done = set()
if out.exists():
    done = {json.loads(l)['cid'] for l in out.read_text().splitlines() if l.strip()}
today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)  # the study in reports/ was run on 2026-12-01
with out.open('a') as f:
    for d in range(1, 29):
        lo, hi = today - timedelta(days=d), today - timedelta(days=d - 1)
        pool, offset = [], 0
        while offset < 2000:
            page = api._request('GET', f'{GAMMA}/markets', params={
                'closed': 'true', 'limit': 100, 'offset': offset, 'volume_num_min': min_volume,
                'end_date_min': lo.strftime('%Y-%m-%dT%H:%M:%SZ'), 'end_date_max': hi.strftime('%Y-%m-%dT%H:%M:%SZ')})
            pool.extend(page); offset += 100
            if len(page) < 100: break
        keep = []
        for m in pool:
            try:
                prices = [float(x) for x in json.loads(m.get('outcomePrices') or '[]')]
            except ValueError:
                continue
            if 'updown' in m.get('slug', '') or not token_ids(m) or not m.get('closedTime') or sorted(prices) != [0.0, 1.0]:
                continue
            keep.append((m, prices[0]))
        rng.shuffle(keep)
        n = 0
        for m, yes_won in keep[:per_day]:
            if m['conditionId'] in done: continue
            close = int(_when(m['closedTime']).timestamp())
            try:
                h = api._request('GET', f'{CLOB}/prices-history', params={
                    'market': token_ids(m)[0], 'startTs': close - 7 * 86400, 'endTs': close, 'fidelity': 10}).get('history') or []
            except Exception as e:
                print('skip', m['slug'][:40], str(e)[:60], flush=True); continue
            sched = m.get('feeSchedule') or {}
            f.write(json.dumps({
                'cid': m['conditionId'], 'slug': m['slug'], 'event': ((m.get('events') or [{}])[0].get('id')) or m['conditionId'],
                'cat': category(m), 'fee_rate': float(sched.get('rate') or 0) if m.get('feesEnabled') else 0.0,
                'fee_exp': float(sched.get('exponent') or 1), 'volume': m.get('volumeNum'), 'close': close,
                'end': m.get('endDate'), 'game': m.get('gameStartTime'), 'yes_won': yes_won,
                'path': [(int(x['t']), float(x['p'])) for x in h]}) + '\n')
            f.flush(); n += 1
        print(f'{lo:%Y-%m-%d}: pool {len(pool)} usable {len(keep)} written {n}', flush=True)
