"""Screen collector: Kalshi 15-minute crypto markets and Polymarket 15-minute Up or Down, both books side by side.
Usage: kalshi15_books.py OUTDIR END_UNIX   (public data only; one JSON line per asset per tick in OUTDIR/books.jsonl)"""
import sys, json, time, calendar, requests
from concurrent.futures import ThreadPoolExecutor
OUT, END = sys.argv[1], int(sys.argv[2]); STEP = 2.5
K = "https://api.elections.kalshi.com/trade-api/v2"; G = "https://gamma-api.polymarket.com"; C = "https://clob.polymarket.com"
S = requests.Session(); S.headers["User-Agent"] = "research-screen/0.1"
ASSETS = {"btc": "KXBTC15M", "eth": "KXETH15M"}
ts = lambda s: calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
wait = {"until": 0}                                   # set after a 429: skip that venue until then
def call(method, url, **kw):
    try:
        r = S.request(method, url, timeout=4, **kw)
        if r.status_code == 429: wait["until"] = time.time() + 10; return None
        return r.json() if r.status_code == 200 else None
    except Exception: return None
def meta(asset, start):
    """the two markets for the window that starts at `start`; None for a side that is not listed yet"""
    out = {"start": start, "k": None, "pm": None, "checked": time.time()}
    for m in (call("GET", K + "/markets", params={"series_ticker": ASSETS[asset], "status": "open", "limit": 5}) or {}).get("markets") or []:
        if ts(m["close_time"]) == start + 900: out["k"] = {"ticker": m["ticker"], "strike": m.get("floor_strike")}
    e = call("GET", G + "/events", params={"slug": f"{asset}-updown-15m-{start}", "_": int(time.time())})
    if e:
        m = e[0]["markets"][0]; up, down = json.loads(m["clobTokenIds"])
        out["pm"] = {"up": up, "down": down, "ref": (e[0].get("eventMetadata") or {}).get("priceToBeat")}
    return out
top = lambda levels, best: [[float(x["price"]), float(x["size"])] for x in sorted(levels, key=lambda x: float(x["price"]), reverse=best == "high")[:5]]
cur = {}
with ThreadPoolExecutor(4) as ex, open(OUT + "/books.jsonl", "a") as f:
    while time.time() < END:
        t0 = time.time(); start = int(t0) // 900 * 900
        for a in ASSETS:                              # new window, or a side still missing, or the reference not published yet
            c = cur.get(a)
            if not c or c["start"] != start or ((not c["k"] or not c["pm"] or not c["k"]["strike"] or not c["pm"]["ref"]) and t0 - c["checked"] > (5 if not c["k"] or not c["pm"] else 20)):
                cur[a] = meta(a, start)
        if t0 < wait["until"]: time.sleep(STEP); continue
        kb = {a: ex.submit(call, "GET", K + f"/markets/{c['k']['ticker']}/orderbook", params={"depth": 5}) for a, c in cur.items() if c["k"]}
        toks = [c["pm"][s] for c in cur.values() if c["pm"] for s in ("up", "down")]
        pb = {b["asset_id"]: b for b in (call("POST", C + "/books", json=[{"token_id": x} for x in toks]) or [])} if toks else {}
        for a, c in cur.items():
            row = {"t": round(t0, 2), "asset": a, "start": start, "k_strike": c["k"] and c["k"]["strike"], "pm_ref": c["pm"] and c["pm"]["ref"], "k": None, "pm": None}
            ob = (kb[a].result() or {}).get("orderbook_fp") if a in kb else None
            if ob:                                    # Kalshi lists resting bids only: an offer of Yes is a bid for No at 1 - price
                row["k"] = {s: [[float(p), float(q)] for p, q in reversed(ob.get(s + "_dollars") or [])] for s in ("yes", "no")}
            if c["pm"] and c["pm"]["up"] in pb and c["pm"]["down"] in pb:
                row["pm"] = {s: {"bids": top(pb[c["pm"][s]]["bids"], "high"), "asks": top(pb[c["pm"][s]]["asks"], "low")} for s in ("up", "down")}
            row["dt"] = round(time.time() - t0, 2)    # how long the tick took: the two books are that far apart at most
            f.write(json.dumps(row) + "\n")
        f.flush(); time.sleep(max(0.2, STEP - (time.time() - t0)))
