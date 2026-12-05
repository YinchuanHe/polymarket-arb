"""Day-ahead hourly forecasts per station (Open-Meteo previous runs). Re-runnable; saves after every station."""
import sys, json, re, time, os, requests
S = sys.argv[1]
rows = json.load(open(f'{S}/events.json'))
ids = sorted({r['icao'] for r in rows})
path = f'{S}/forecasts.json'
fc = json.load(open(path)) if os.path.exists(path) else {}
info = {}
for i in range(0, len(ids), 40):
    for attempt in range(5):
        try:
            r = requests.get('https://aviationweather.gov/api/data/stationinfo', params={'ids': ','.join(ids[i:i + 40]), 'format': 'json'}, timeout=20)
            for s in r.json(): info[s['icaoId']] = (s['lat'], s['lon'])
            break
        except Exception: time.sleep(4)
for icao in ids:
    if icao in fc or icao not in info: continue
    lat, lon = info[icao]
    for attempt in range(8):
        try:
            r = requests.get('https://previous-runs-api.open-meteo.com/v1/forecast', params={
                'latitude': lat, 'longitude': lon, 'hourly': 'temperature_2m,temperature_2m_previous_day1,temperature_2m_previous_day2',
                'past_days': 24, 'forecast_days': 2, 'timezone': 'auto'}, timeout=15)
            j = r.json(); h = j['hourly']
            fc[icao] = dict(lat=lat, lon=lon, offset=j['utc_offset_seconds'], time=h['time'], now=h['temperature_2m'], d1=h['temperature_2m_previous_day1'], d2=h['temperature_2m_previous_day2'])
            json.dump(fc, open(path, 'w')); print(icao, 'ok', flush=True)
            break
        except Exception as ex:
            print(icao, 'retry', attempt, str(ex)[:60], flush=True); time.sleep(5 + 3 * attempt)
    time.sleep(0.5)
print('forecasts', len(fc), 'of', len(ids), flush=True)
