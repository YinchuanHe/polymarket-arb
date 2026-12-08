"""Taker trades of a sample of Polymarket 15-minute Bitcoin markets, to see what a signal known at the
start of the window could really be bought at.

    python research/gp15/pull_opens.py WORKDIR [DAYS STEP KEEP OUT [SLUG SECONDS]]    # e.g. 120 1 120 opens_5m.json btc-updown-5m 300

Takes every STEP-th window of the last DAYS days. Writes WORKDIR/OUT (opens.json): per market the start
time, the outcome, the fee rate and its taker trades from a minute before the start to KEEP seconds after
it (900, the whole window, by default) as [seconds from start, 1 if the taker ended up longer Up else 0,
price of Up implied, dollars]. KEEP may also be ranges of seconds such as -60:12,55:72 to keep only those.
"""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

GAMMA = "https://gamma-api.polymarket.com/events"
TRADES = "https://data-api.polymarket.com/v2/trades"
session = requests.Session()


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


def market(start, keep=((-60, 900),), slug="btc-updown-15m"):
    events = get(GAMMA, {"slug": f"{slug}-{start}"})
    if not events:
        return None
    m = events[0]["markets"][0]
    prices = json.loads(m.get("outcomePrices") or "[]")
    if not m.get("closed") or len(prices) != 2 or {prices[0], prices[1]} != {"0", "1"}:
        return None
    rows, cursor = [], None
    while True:
        params = {"condition": m["conditionId"], "limit": 500, "takerOnly": "true"}
        if cursor:
            params["cursor"] = cursor
        page = get(TRADES, params)
        if page is None:
            return None
        for t in page["data"]:
            up_token = t["outcome_index"] == 0
            buys = t["side"] == "BUY"
            rows.append([t["timestamp"] - start, int(up_token == buys), round(t["price"] if up_token else 1 - t["price"], 4),
                         round(t["size"] * t["price"], 2)])
        cursor = page["pagination"].get("next_cursor")
        if not page["pagination"].get("has_more") or not page["data"] or page["data"][-1]["timestamp"] < start - 60:
            break
    fee = m.get("feeSchedule") or {}
    return {"start": start, "up": prices[0] == "1", "volume": float(m.get("volume") or 0),
            "fee": [fee.get("rate"), fee.get("exponent")] if m.get("feesEnabled") else [0, 1],
            "trades": sorted(r for r in rows if any(lo <= r[0] <= hi for lo, hi in keep))}


def main():
    work = Path(sys.argv[1])
    days, step = (int(sys.argv[2]), int(sys.argv[3])) if len(sys.argv) > 3 else (40, 7)
    keep, out = (sys.argv[4], sys.argv[5]) if len(sys.argv) > 5 else ("900", "opens.json")
    keep = [tuple(int(v) for v in part.split(":")) for part in keep.split(",")] if ":" in keep else [(-60, int(keep))]
    slug, window = (sys.argv[6], int(sys.argv[7])) if len(sys.argv) > 7 else ("btc-updown-15m", 900)
    last = (int(time.time()) // window - 2 - 900 // window) * window
    starts = list(range(last - days * 86400, last, window * step))
    with ThreadPoolExecutor(12) as pool:
        found = [m for m in pool.map(lambda start: market(start, keep, slug), starts) if m]
    (work / out).write_text(json.dumps(found))
    print(len(starts), "windows asked,", len(found), "read")


if __name__ == "__main__":
    main()
