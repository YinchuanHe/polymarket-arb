"""Gamma metadata for every sampled market: category, end and start times, reward settings, volume."""
import sys, json, os, time, glob
import duckdb, requests
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.paper import category, reward_terms
out = 'meta.json'
meta = json.load(open(out)) if os.path.exists(out) else {}
ids = set()
for d in glob.glob('blocks/*/sel.parquet'):
    ids |= {r[0] for r in duckdb.sql(f"select market from '{d}'").fetchall()}
todo = sorted(ids - set(meta)); print('markets', len(ids), 'to fetch', len(todo), flush=True)
s = requests.Session(); s.headers['User-Agent'] = 'pmarb-scanner/0.1'
for i in range(0, len(todo), 40):
    chunk = todo[i:i + 40]
    got = []
    for closed in ('true', 'false'):
        for attempt in range(4):
            try:
                r = s.get('https://gamma-api.polymarket.com/markets', params=[('condition_ids', c) for c in chunk] + [('closed', closed), ('limit', 100)], timeout=30)
                got += r.json(); break
            except Exception as e:
                time.sleep(2 + attempt)
    for m in got:
        t = reward_terms(m)
        meta[m['conditionId']] = dict(slug=m.get('slug'), cat=category(m), end=m.get('endDate'), game=m.get('gameStartTime'), closed_time=m.get('closedTime'),
                                      volume=float(m.get('volumeNum') or 0), event=((m.get('events') or [{}])[0].get('id')), neg=m.get('negRisk'),
                                      fee=(m.get('feeSchedule') or {}).get('rate') if m.get('feesEnabled') else 0, created=m.get('createdAt'), **t)
    for c in chunk: meta.setdefault(c, None)
    if (i // 40) % 10 == 0:
        json.dump(meta, open(out, 'w')); print('fetched', i + len(chunk), flush=True)
json.dump(meta, open(out, 'w')); print('done', len(meta), 'found', sum(v is not None for v in meta.values()), flush=True)
