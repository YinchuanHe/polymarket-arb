"""Screen: after a daily "above K at noon" crypto market's deciding minute, how long does the winning side stay cheap? Usage: after_end.py OUTDIR"""
import sys, json, time, requests
from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor
OUT = sys.argv[1]; MONTH = 'january february march april may june july august september october november december'.split()
def get(url, params=None):
    for a in range(5):
        try:
            r = requests.get(url, params=params, headers={"User-Agent": "pmarb-scanner/0.1"}, timeout=40)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + a)
    return None
jobs = []; d = date(2026, 10, 20)
while d < date(2026, 12, 6):
    for coin in ("bitcoin", "ethereum", "solana", "xrp"):
        for e in get("https://gamma-api.polymarket.com/events", {"slug": f"{coin}-above-on-{MONTH[d.month - 1]}-{d.day}-2026"}) or []:
            for m in e.get("markets") or []:
                try: prices = list(map(float, json.loads(m["outcomePrices"]))); toks = json.loads(m["clobTokenIds"]); end = int(time.mktime(time.strptime(m["endDate"][:19], "%Y-%m-%dT%H:%M:%S"))) - time.timezone
                except Exception: continue
                if m.get("closed") and sorted(prices) == [0.0, 1.0]: jobs.append({"coin": coin, "slug": m["slug"], "end": end, "tok": toks[prices.index(1.0)], "closed": m.get("closedTime"), "volume": float(m.get("volumeNum") or 0)})
    d += timedelta(days=1)
print("markets", len(jobs), flush=True)
def one(j):
    h = (get("https://clob.polymarket.com/prices-history", {"market": j["tok"], "startTs": j["end"] - 1800, "endTs": j["end"] + 6 * 3600, "fidelity": 1}) or {}).get("history") or []
    j["path"] = [(x["t"] - j["end"], x["p"]) for x in h]; return j
with ThreadPoolExecutor(8) as ex: rows = list(ex.map(one, jobs))
json.dump(rows, open(OUT + "/after_end.json", "w")); print("done", len(rows))
