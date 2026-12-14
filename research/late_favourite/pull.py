"""Trial 42 data: taker trades in the last 60 seconds of 5-minute Bitcoin markets between two start times.
Usage: pull.py OUTFILE FIRST_START LAST_START [SLUG WINDOW]     # starts in unix seconds, both inclusive

Writes a JSON list, one row a resolved market: start, whether Up won, the fee rate, the reference and final price,
and the taker trades stamped from 60 seconds before the end to 5 after it as
[seconds left, 1 if the taker bought Up or sold Down, price paid for that side, shares]. Read requests only.
"""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

OUT, FIRST, LAST = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
SLUG, WINDOW = (sys.argv[4], int(sys.argv[5])) if len(sys.argv) > 5 else ("btc-updown-5m", 300)
session = requests.Session()
session.headers["User-Agent"] = "research-screen/0.1"


def get(url, params):
    for attempt in range(6):
        try:
            r = session.get(url, params=params, timeout=30)
            if r.status_code == 200:
                return r.json()
        except requests.RequestException:
            pass
        time.sleep(1 + 2 * attempt)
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
        page = get("https://data-api.polymarket.com/v2/trades",
                   {"condition": m["conditionId"], "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})})
        if page is None:
            return None
        for t in page["data"]:
            up_token, buys = t["outcome_index"] == 0, t["side"] == "BUY"
            if -5 <= end - t["timestamp"] <= 60:
                long_up = up_token == buys
                cost = t["price"] if buys else 1 - t["price"]   # what the taker paid for the side it ended longer
                rows.append([end - t["timestamp"], int(long_up), round(cost, 4), round(t["size"], 2)])
        cursor = page["pagination"].get("next_cursor")
        if not page["pagination"].get("has_more") or not page["data"] or page["data"][-1]["timestamp"] < end - 60:
            break
    meta = events[0].get("eventMetadata") or {}
    return {"start": start, "up": prices[0] == "1", "rate": (m.get("feeSchedule") or {}).get("rate") if m.get("feesEnabled") else 0,
            "beat": meta.get("priceToBeat"), "final": meta.get("finalPrice"), "trades": rows[::-1]}


starts = list(range(FIRST - FIRST % WINDOW, LAST + 1, WINDOW))
with ThreadPoolExecutor(12) as pool:
    found = [m for m in pool.map(market, starts) if m]
json.dump(found, open(OUT, "w"))
print(len(starts), "asked,", len(found), "read")
