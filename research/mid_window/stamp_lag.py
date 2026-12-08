"""How late are the trade times of the Data API? Watch live 5-minute Bitcoin markets and compare.

    python research/mid_window/stamp_lag.py WORKDIR [MARKETS]

Polls the order-book service's last trade price of the Up token several times a second and notes when each
change is first seen (clock corrected to the server's Date header). Afterwards reads the same market's trades
from the Data API and, for each price change seen live, finds the trade that made it. Prints time stamped minus
time seen: above zero means the stamp is later than the trade really happened.
"""
import json
import sys
import time
from email.utils import parsedate_to_datetime
from pathlib import Path

import numpy as np
import requests

session = requests.Session()


def watch(start):
    event = session.get("https://gamma-api.polymarket.com/events", params={"slug": f"btc-updown-5m-{start}"}, timeout=20).json()[0]
    market = event["markets"][0]
    token = json.loads(market["clobTokenIds"])[0]
    seen, offsets, last = [], [], None
    while time.time() < start + 300:
        try:
            sent = time.time()
            r = session.get("https://clob.polymarket.com/last-trade-price", params={"token_id": token}, timeout=5)
            got = time.time()
            price = float(r.json()["price"])
            offsets.append(parsedate_to_datetime(r.headers["Date"]).timestamp() + 0.5 - got)
        except (requests.RequestException, KeyError, ValueError):
            continue
        if last is not None and price != last:
            seen.append(((sent + got) / 2, last, price, got - sent))
        last = price
        time.sleep(0.15)
    return market["conditionId"], token, seen, float(np.median(offsets))


def stamped(condition, token):
    rows, cursor = [], None
    while True:
        params = {"condition": condition, "limit": 500, "takerOnly": "true"}
        if cursor:
            params["cursor"] = cursor
        page = session.get("https://data-api.polymarket.com/v2/trades", params=params, timeout=30).json()
        rows += [(t["timestamp"], t["price"]) for t in page["data"] if t["token_id"] == token]
        cursor = page["pagination"].get("next_cursor")
        if not page["pagination"].get("has_more") or not page["data"]:
            return sorted(rows)


def main():
    work, count = Path(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 2
    lags, record = [], []
    for _ in range(count):
        start = (int(time.time()) // 300 + 1) * 300
        time.sleep(max(0, start - time.time()))
        condition, token, seen, offset = watch(start)
        time.sleep(60)  # let the last trades reach the Data API
        trades = stamped(condition, token)
        changes = [(trades[j][0], trades[j - 1][1], trades[j][1]) for j in range(1, len(trades)) if trades[j][1] != trades[j - 1][1]]
        matched = 0
        for when, old, new, took in seen:
            near = [s for s, a, b in changes if (round(a, 4), round(b, 4)) == (round(old, 4), round(new, 4)) and abs(s - (when + offset)) < 20]
            if len(near) == 1:
                lags.append(near[0] - (when + offset))
                matched += 1
        record.append({"start": start, "seen": len(seen), "matched": matched, "clock_offset": offset, "trades": len(trades)})
        print(f"market {start}: {len(trades)} Up-token trades stamped, {len(seen)} price changes seen live, {matched} matched one to one; "
              f"local clock is {offset:+.2f}s from the server's", flush=True)
    lags = np.array(lags)
    if len(lags):
        print(f"stamp minus time seen, seconds: median {np.median(lags):+.1f}, 10th to 90th percentile {np.percentile(lags, 10):+.1f} to {np.percentile(lags, 90):+.1f}, "
              f"share later than 2s {np.mean(lags > 2):.0%}, n {len(lags)}")
        print("(a stamp is a whole second and the poll sees a change up to 0.3s late, so about -0.5s is what no delay looks like)")
    (work / "stamp_lag.json").write_text(json.dumps({"lags": lags.tolist(), "markets": record}))


if __name__ == "__main__":
    main()
