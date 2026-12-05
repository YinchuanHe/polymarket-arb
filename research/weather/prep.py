"""Weather study, step 1: download the closed daily temperature events and parse them.

    python research/weather/prep.py WORKDIR

Output WORKDIR/events.json: one row per event with station, local date, unit, buckets (lo, hi in whole
degrees, inclusive), token ids and the winning bucket. Step 2 is forecasts.py, step 3 prices.py, step 4 backtest.py.
"""
import sys, os, json, re, time, requests
from datetime import datetime
S = sys.argv[1]
os.makedirs(S, exist_ok=True)
if not os.path.exists(f'{S}/events_raw.json'):
    evs = []
    for off in range(0, 1500, 100):  # closed weather events, newest first
        page = requests.get('https://gamma-api.polymarket.com/events', timeout=60, params={
            'closed': 'true', 'limit': 100, 'offset': off, 'tag_slug': 'weather', 'order': 'endDate', 'ascending': 'false'}).json()
        evs.extend(page)
        if len(page) < 100: break
    json.dump(evs, open(f'{S}/events_raw.json', 'w'))
evs = json.load(open(f'{S}/events_raw.json'))
SLUG = re.compile(r'^(highest|lowest)-temperature-in-(.+)-on-([a-z]+)-(\d+)-(\d{4})$')
ICAO = re.compile(r'\(([A-Z]{4})\)')
MONTHS = {m: i + 1 for i, m in enumerate('january february march april may june july august september october november december'.split())}
def bucket(title):
    unit = 'F' if '°F' in title else 'C' if '°C' in title else None
    nums = [int(x) for x in re.findall(r'-?\d+', title.replace('–', '-').replace('−', '-'))] if unit else []
    t = title.lower()
    if not nums: return None
    if 'or below' in t or 'or lower' in t: return unit, -999, nums[0]
    if 'or higher' in t or 'or above' in t: return unit, nums[0], 999
    m = re.match(r'^\s*(-?\d+)\s*-\s*(-?\d+)', title.replace('–', '-'))
    if m: return unit, int(m.group(1)), int(m.group(2))
    return unit, nums[0], nums[0]
rows, bad = [], 0
for e in evs:
    m = SLUG.match(e['slug'])
    if not m or not e.get('closed'): continue
    kind, city, mon, day, year = m.groups()
    ms = e.get('markets') or []
    icao = ICAO.search(ms[0].get('description') or '') if ms else None
    bs = []
    for mk in ms:
        b = bucket(mk.get('groupItemTitle') or '')
        try:
            won = json.loads(mk.get('outcomePrices') or '[]')[0] in ('1', 1, '1.0')
            tok = json.loads(mk.get('clobTokenIds') or '[]')[0]
        except Exception:
            b = None
        if not b: bs = None; break
        bs.append(dict(unit=b[0], lo=b[1], hi=b[2], tok=tok, won=won, cid=mk.get('conditionId'), fee=(mk.get('feeSchedule') or {}).get('rate') or 0))
    if not icao or not bs or sum(b['won'] for b in bs) != 1 or mon not in MONTHS:
        bad += 1; continue
    bs.sort(key=lambda b: (b['lo'], b['hi']))
    rows.append(dict(slug=e['slug'], kind=kind, city=city, date=f'{year}-{MONTHS[mon]:02d}-{int(day):02d}', icao=icao.group(1),
                     unit=bs[0]['unit'], buckets=bs, winner=next(i for i, b in enumerate(bs) if b['won']), volume=float(e.get('volume') or 0)))
print('events parsed', len(rows), 'skipped', bad, 'stations', len({r['icao'] for r in rows}), 'dates', min(r['date'] for r in rows), max(r['date'] for r in rows))
json.dump(rows, open(f'{S}/events.json', 'w'))
