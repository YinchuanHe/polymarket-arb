"""Screen: after a sharp one-minute move in a busy non-sports market, does the price keep going? Usage: jumps.py OUTDIR"""
import sys, json, time, requests
from concurrent.futures import ThreadPoolExecutor
OUT = sys.argv[1]
def get(url, params=None):
    for a in range(5):
        try:
            r = requests.get(url, params=params, headers={"User-Agent": "pmarb-scanner/0.1"}, timeout=40)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + a)
    return None
mk = []
for off in range(0, 600, 100):
    for e in get("https://gamma-api.polymarket.com/events", {"closed": "false", "order": "volume24hr", "ascending": "false", "limit": 100, "offset": off}) or []:
        tags = {t.get("slug") for t in e.get("tags") or []}
        if tags & {"sports", "esports", "games", "crypto", "crypto-prices", "weather"}: continue
        for m in e.get("markets") or []:
            try: tok = json.loads(m["clobTokenIds"])[0]; p = float(json.loads(m["outcomePrices"])[0])
            except Exception: continue
            if float(m.get("volume24hr") or 0) >= 20000 and 0.05 <= p <= 0.95: mk.append({"slug": m["slug"], "tok": tok, "v24": float(m["volume24hr"]), "tags": sorted(tags)[:6]})
mk = sorted(mk, key=lambda m: -m["v24"])[:150]; print("markets", len(mk), flush=True)
now = int(time.time())
def one(m):
    pts = {}
    for day in range(14):
        h = (get("https://clob.polymarket.com/prices-history", {"market": m["tok"], "startTs": now - (day + 1) * 86400, "endTs": now - day * 86400, "fidelity": 1}) or {}).get("history") or []
        for x in h: pts[x["t"] // 60] = x["p"]
    m["path"] = sorted(pts.items()); return m
with ThreadPoolExecutor(8) as ex: rows = list(ex.map(one, mk))
json.dump(rows, open(OUT + "/jumps.json", "w")); print("done", len(rows), sum(len(r["path"]) for r in rows))
