"""Resolved markets of the 28 days before a given date, listed by volume band.

Usage: collect.py WORK 2026-12-01
Every closed non-sports market with a final volume of $50 to $200,000 whose end date falls in the window,
plus about one in thirty sports markets. The bands only get round the listing's offset limit; the analysis
does not use final volume. Writes WORK/markets.jsonl.
"""
import sys, os, json, time, zlib
from datetime import datetime, timedelta, timezone
import requests
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.paper import category, _when
W = sys.argv[1]
BANDS = ((50, 500), (500, 2000), (2000, 20000), (20000, 200000))
ses = requests.Session(); ses.headers['User-Agent'] = 'pmarb-scanner/0.1'
def get(params):
    for a in range(5):
        try:
            r = ses.get('https://gamma-api.polymarket.com/markets', params=params, timeout=40)
            if r.status_code == 200: return r.json()
            if r.status_code == 422: return []
        except Exception: pass
        time.sleep(1.5 + a)
    return []
path = f'{W}/markets.jsonl'
if not os.path.exists(path):
    today = datetime.strptime(sys.argv[2], '%Y-%m-%d').replace(tzinfo=timezone.utc); n = 0
    with open(path, 'w') as f:
        for d in range(1, 29):
            lo_t, hi_t = today - timedelta(days=d), today - timedelta(days=d - 1)
            for lo, hi in BANDS:
                kept = 0
                for off in range(0, 2100, 100):
                    page = get({'closed': 'true', 'limit': 100, 'offset': off, 'volume_num_min': lo, 'volume_num_max': hi,
                                'end_date_min': lo_t.strftime('%Y-%m-%dT%H:%M:%SZ'), 'end_date_max': hi_t.strftime('%Y-%m-%dT%H:%M:%SZ')})
                    for m in page:
                        slug = m.get('slug') or ''
                        try:
                            prices = [float(x) for x in json.loads(m.get('outcomePrices') or '[]')]
                            close = int(_when(m['closedTime']).timestamp())
                        except Exception: continue
                        if 'updown' in slug or 'up-or-down' in slug or sorted(prices) != [0.0, 1.0]: continue
                        cat = category(m); sports = cat.startswith('sports')
                        if sports and zlib.crc32(m['conditionId'].encode()) % 30: continue
                        f.write(json.dumps({'cid': m['conditionId'], 'slug': slug, 'q': (m.get('question') or '')[:120], 'cat': cat, 'sports': sports, 'band': lo,
                                            'volume': float(m.get('volumeNum') or 0), 'close': close, 'yes_won': prices[0], 'neg': bool(m.get('negRisk')),
                                            'event': ((m.get('events') or [{}])[0].get('id')) or m['conditionId'],
                                            'fee': float((m.get('feeSchedule') or {}).get('rate') or 0) if m.get('feesEnabled') else 0.0,
                                            'created': (m.get('createdAt') or '')[:19]}) + '\n'); kept += 1; n += 1
                    if len(page) < 100: break
            print(f'{lo_t:%Y-%m-%d}: total kept so far {n}', flush=True)
