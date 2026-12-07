"""Hourly funding of every Polymarket perpetual, back to its listing. Usage: pull.py WORKDIR. Public data."""
import sys, json, time, requests
from concurrent.futures import ThreadPoolExecutor
W = sys.argv[1]; API = "https://api.perpetuals.polymarket.com/v1/info"
def get(path, params=None):
    for a in range(6):
        try:
            r = requests.get(API + path, params=params, headers={"User-Agent": "pmarb-scanner/0.1"}, timeout=30)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + a)
    return None
ins = get("/instruments") or []; tick = {t["instrument_id"]: t for t in get("/tickers") or []}
def funding(i):
    rows, end, empty = [], int(time.time() * 1000), 0
    while empty < 3:  # 96 hours a request; stop after 12 empty days
        data = (get("/funding", {"instrument_id": i["instrument_id"], "start_timestamp": end - 96 * 3600 * 1000, "end_timestamp": end}) or {}).get("data") or []
        empty = 0 if data else empty + 1
        rows += [(int(x["timestamp"]), float(x["funding_rate"])) for x in data]; end -= 96 * 3600 * 1000
    return i["symbol"], sorted(set(rows))
with ThreadPoolExecutor(6) as ex: F = dict(ex.map(funding, ins))
json.dump({"pulled": int(time.time()), "instruments": [{"symbol": i["symbol"], "category": i.get("category"), "max_leverage": i.get("max_leverage"), "min_notional": i.get("min_notional"), "ticker": tick.get(i["instrument_id"])} for i in ins], "funding": F}, open(W + "/funding.json", "w"))
print("markets", len(F), "hours", sum(len(v) for v in F.values()))
