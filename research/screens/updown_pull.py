"""Pull the taker trade tape of recent 5-minute Bitcoin up/down markets. Usage: pull_updown.py OUTDIR N_MARKETS"""
import sys, json, time, os, threading, requests
from concurrent.futures import ThreadPoolExecutor
OUT, N = sys.argv[1], int(sys.argv[2]); loc = threading.local()
def ses():
    if not hasattr(loc, "s"): loc.s = requests.Session(); loc.s.headers["User-Agent"] = "research-screen/0.1"
    return loc.s
def get(url, params):
    for a in range(6):
        try:
            r = ses().get(url, params=params, timeout=40)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None
def one(t):
    path = f"{OUT}/{t}.json"
    if os.path.exists(path): return 1
    ev = get("https://gamma-api.polymarket.com/events", {"slug": f"btc-updown-5m-{t}"})
    if not ev: return 0
    m = ev[0]["markets"][0]
    if not m.get("closed"): return 0
    px = json.loads(m["outcomePrices"])
    if sorted(px) != ["0", "1"]: return 0
    trades, cursor = [], None
    for _ in range(40):
        q = {"condition": m["conditionId"], "limit": 1000, **({"cursor": cursor} if cursor else {})}
        j = get("https://data-api.polymarket.com/v2/trades", q)
        if j is None: return 0
        trades += [(x["timestamp"], x["outcome_index"], x["side"], x["price"], x["size"]) for x in j["data"]]
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not (j.get("pagination") or {}).get("has_more") or not cursor: break
    json.dump({"t": t, "up_won": px[0] == "1", "volume": float(m.get("volume") or 0), "fee": m.get("feeSchedule"), "trades": trades}, open(path, "w"))
    return 1
t0 = int(time.time()) // 300 * 300 - 900
with ThreadPoolExecutor(8) as ex: got = sum(ex.map(one, [t0 - 300 * k for k in range(N)]))
print("markets saved", got, "of", N)
