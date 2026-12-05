"""Screen: how big, how wide and how costly is each family of markets? Usage: census.py OUTDIR"""
import sys, json, time, requests
OUT = sys.argv[1]; s = requests.Session(); s.headers["User-Agent"] = "pmarb-scanner/0.1"
def get(url, params):
    for a in range(5):
        try:
            r = s.get(url, params=params, timeout=60)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    return []
ev = []
while len(ev) < 12000:
    page = get("https://gamma-api.polymarket.com/events", {"closed": "false", "active": "true", "limit": 100, "offset": len(ev), "order": "volume24hr", "ascending": "false"})
    if not page: break
    for e in page:
        ev.append({"slug": e.get("slug"), "title": e.get("title"), "tags": [t.get("slug") for t in e.get("tags") or []], "series": e.get("seriesSlug"), "created": e.get("createdAt"), "end": e.get("endDate"),
                   "v24": e.get("volume24hr") or 0, "v1w": e.get("volume1wk") or 0, "negRisk": e.get("negRisk"),
                   "markets": [{"q": m.get("question"), "bid": m.get("bestBid"), "ask": m.get("bestAsk"), "v24": m.get("volume24hr") or 0, "liq": m.get("liquidityNum") or 0,
                                "fee": (m.get("feeSchedule") or {}).get("rate") if m.get("feesEnabled") else 0, "min": m.get("orderMinSize"), "end": m.get("endDate"),
                                "rew": sum((c.get("rewardsDailyRate") or 0) for c in m.get("clobRewards") or [])} for m in e.get("markets") or [] if not m.get("closed")]})
    if len(page) < 100: break
    if len(ev) % 1000 == 0: print("events", len(ev), flush=True)
ser = []
while len(ser) < 3000:
    page = get("https://gamma-api.polymarket.com/series", {"limit": 100, "offset": len(ser), "order": "createdAt", "ascending": "false"})
    if not page: break
    ser += [{"slug": x.get("slug"), "title": x.get("title"), "created": x.get("createdAt"), "v24": x.get("volume24hr") or 0, "vol": x.get("volume") or 0, "rec": x.get("recurrence")} for x in page]
    if len(page) < 100 or (page[-1].get("createdAt") or "") < "2026-10-01": break
json.dump({"events": ev, "series": ser}, open(OUT + "/census.json", "w")); print("events", len(ev), "series", len(ser), flush=True)
