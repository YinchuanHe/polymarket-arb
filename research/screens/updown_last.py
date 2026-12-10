"""Screen: what did takers pay in the last 90 seconds of 5-minute "Up or Down" markets, and did it pay?
Usage: updown_last.py OUTDIR N_MARKETS [SLUG WINDOW]      # e.g. 1500 btc-updown-5m 300

Writes OUTDIR/last_<slug>.json: per market its start, outcome, fee rate, reference and final price, and the taker
trades from 90 seconds before the end to 60 after it as [seconds left, 1 if the taker ended longer Up, Up price, dollars].
"""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

OUT, N = sys.argv[1], int(sys.argv[2])
SLUG, WINDOW = (sys.argv[3], int(sys.argv[4])) if len(sys.argv) > 4 else ("btc-updown-5m", 300)
session = requests.Session()
session.headers["User-Agent"] = "research-screen/0.1"


def get(url, params):
    for attempt in range(5):
        try:
            r = session.get(url, params=params, timeout=30)
            if r.status_code == 200:
                return r.json()
        except requests.RequestException:
            pass
        time.sleep(1 + attempt)
    return None


def market(start):
    events = get("https://gamma-api.polymarket.com/events", {"slug": f"{SLUG}-{start}"})
    if not events:
        return None
    m, end = events[0]["markets"][0], start + WINDOW
    prices = json.loads(m.get("outcomePrices") or "[]")
    if not m.get("closed") or sorted(prices) != ["0", "1"]:
        return None
    rows, cursor = [], None
    while True:  # the tape comes newest first, so the end of the market is on the first pages
        page = get("https://data-api.polymarket.com/v2/trades", {"condition": m["conditionId"], "limit": 500, "takerOnly": "true",
                                                                 **({"cursor": cursor} if cursor else {})})
        if page is None:
            return None
        for t in page["data"]:
            up_token, buys = t["outcome_index"] == 0, t["side"] == "BUY"
            if -60 <= end - t["timestamp"] <= 90:
                rows.append([end - t["timestamp"], int(up_token == buys), round(t["price"] if up_token else 1 - t["price"], 4),
                             round(t["size"] * t["price"], 2)])
        cursor = page["pagination"].get("next_cursor")
        if not page["pagination"].get("has_more") or not page["data"] or page["data"][-1]["timestamp"] < end - 90:
            break
    meta = events[0].get("eventMetadata") or {}
    return {"start": start, "up": prices[0] == "1", "rate": (m.get("feeSchedule") or {}).get("rate") if m.get("feesEnabled") else 0,
            "beat": meta.get("priceToBeat"), "final": meta.get("finalPrice"), "volume": float(m.get("volume") or 0), "trades": rows}


last = (int(time.time()) // WINDOW - 4) * WINDOW
with ThreadPoolExecutor(8) as pool:
    found = [m for m in pool.map(market, range(last - N * WINDOW, last, WINDOW)) if m]
json.dump(found, open(f"{OUT}/last_{SLUG}.json", "w"))
print(N, "asked,", len(found), "read")
