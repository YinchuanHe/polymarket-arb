"""Screen: is there a steady funding payment on Polymarket's perpetual markets? Usage: perp_funding.py OUTDIR"""
import sys, json, time, requests
from concurrent.futures import ThreadPoolExecutor
OUT = sys.argv[1]; API = "https://api.perpetuals.polymarket.com/v1/info"
def get(path, params=None):
    for a in range(5):
        try:
            r = requests.get(API + path, params=params, headers={"User-Agent": "pmarb-scanner/0.1"}, timeout=30)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + a)
    return None
tick = get("/tickers") or []
def funding(t):
    rows, end = [], int(time.time() * 1000)
    for _ in range(12):  # 96 hours a request, back 48 days
        data = (get("/funding", {"instrument_id": t["instrument_id"], "start_timestamp": end - 96 * 3600 * 1000, "end_timestamp": end}) or {}).get("data") or []
        if not data: break
        rows += [(int(x["timestamp"]), float(x["funding_rate"])) for x in data]; end -= 96 * 3600 * 1000
    return t["symbol"], sorted(set(rows))
with ThreadPoolExecutor(6) as ex: F = dict(ex.map(funding, tick))
json.dump({"tickers": tick, "funding": F}, open(OUT + "/perps.json", "w")); print("markets", len(tick), "with funding history", sum(bool(v) for v in F.values()))
