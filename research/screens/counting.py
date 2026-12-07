"""Screen: are the bins of counting markets (posts in a period) priced right a day before they end? Usage: counting.py OUTDIR"""
import sys, json, time, requests
from concurrent.futures import ThreadPoolExecutor
OUT = sys.argv[1]; G = "https://gamma-api.polymarket.com"
def get(url, params=None):
    for a in range(5):
        try:
            r = requests.get(url, params=params, headers={"User-Agent": "pmarb-scanner/0.1"}, timeout=40)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + a)
    return None
events = []
for series in ("elon-tweets", "elon-tweets-48h", "elon-tweet-daily", "trump-truth-social-posts", "trump-truth-social-posts-weekly"):
    for s in get(G + "/series", {"slug": series}) or []:
        events += [(series, e["slug"]) for e in s.get("events") or [] if e.get("closed")]
print("closed events", len(events), flush=True)
def one(item):
    series, slug = item; e = (get(G + "/events", {"slug": slug}) or [None])[0]
    if not e: return None
    out = []
    for m in e.get("markets") or []:
        try: prices = json.loads(m["outcomePrices"]); tok = json.loads(m["clobTokenIds"])[0]; end = int(time.mktime(time.strptime(m["endDate"][:19], "%Y-%m-%dT%H:%M:%S"))) - time.timezone
        except Exception: continue
        if not m.get("closed") or sorted(map(float, prices)) != [0.0, 1.0]: continue
        h = (get("https://clob.polymarket.com/prices-history", {"market": tok, "startTs": end - 3 * 86400, "endTs": end, "fidelity": 60}) or {}).get("history") or []
        px = {}
        for hours in (48, 24, 6):
            before = [x["p"] for x in h if x["t"] <= end - hours * 3600]
            px[hours] = before[-1] if before else None
        out.append({"series": series, "event": slug, "bin": m.get("groupItemTitle"), "end": end, "won": float(prices[0]), "px": px, "volume": float(m.get("volumeNum") or 0), "fee": float((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0.0})
    return out
rows = []
with ThreadPoolExecutor(8) as ex:
    for o in ex.map(one, events[-400:]): rows += o or []
json.dump(rows, open(OUT + "/counting.json", "w")); print("bins", len(rows), "events", len({r["event"] for r in rows}))
