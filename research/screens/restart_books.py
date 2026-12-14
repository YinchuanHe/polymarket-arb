"""Screen (idea 48): are quotes from before an engine stop still resting, and off, when trading comes back?
Usage: restart_books.py OUTDIR UNTIL_UNIX [N_MARKETS=400]

Before the stop: lists the N open markets with the most volume in 24 hours (Gamma) into markets.json (kept if it is
already there) and reads their books. Then reads the books again every 20 seconds until UNTIL_UNIX (every 5 seconds once they answer after a gap),
writing one row a token and read into books.jsonl: time, token, best bid and ask with their sizes. A read that fails
is a row in gaps.jsonl. Read requests only.
"""
import json
import sys
import time

import requests

OUT, UNTIL = sys.argv[1], int(sys.argv[2])
N = int(sys.argv[3]) if len(sys.argv) > 3 else 400
s = requests.Session()
s.headers["User-Agent"] = "research-screen/0.1"


def listing():
    rows, offset = [], 0
    while len(rows) < N and offset < 3000:
        page = s.get("https://gamma-api.polymarket.com/markets", timeout=30, params={
            "closed": "false", "limit": 100, "offset": offset, "order": "volume24hr", "ascending": "false"}).json()
        if not page:
            break
        for m in page:
            try:
                yes, no = json.loads(m["clobTokenIds"])
            except (KeyError, TypeError, ValueError):
                continue
            if m.get("acceptingOrders") and m.get("enableOrderBook"):
                rows.append({"slug": m["slug"], "question": m.get("question"), "condition": m["conditionId"], "yes": yes, "no": no,
                             "end": m.get("endDate"), "volume24hr": float(m.get("volume24hr") or 0), "event": (m.get("events") or [{}])[0].get("slug"),
                             "fee": (m.get("feeSchedule") or {}).get("rate") if m.get("feesEnabled") else 0})
        offset += 100
    return rows[:N]


def read(tokens):
    rows, now = [], time.time()
    for i in range(0, len(tokens), 200):
        r = s.post("https://clob.polymarket.com/books", json=[{"token_id": t} for t in tokens[i:i + 200]], timeout=20)
        r.raise_for_status()
        for b in r.json():
            bids, asks = b.get("bids") or [], b.get("asks") or []
            bid = max(bids, key=lambda x: float(x["price"])) if bids else None
            ask = min(asks, key=lambda x: float(x["price"])) if asks else None
            rows.append([round(now, 1), b["asset_id"], float(bid["price"]) if bid else None, float(bid["size"]) if bid else 0,
                         float(ask["price"]) if ask else None, float(ask["size"]) if ask else 0])
    return rows


try:        # a second start during the stop keeps the first list
    markets = json.load(open(f"{OUT}/markets.json"))
except FileNotFoundError:
    markets = listing()
    json.dump(markets, open(f"{OUT}/markets.json", "w"))
tokens = [m["yes"] for m in markets]          # the YES book mirrors the NO book
print(len(markets), "markets listed", flush=True)
down_since, fast_until = None, 0
with open(f"{OUT}/books.jsonl", "a") as books, open(f"{OUT}/gaps.jsonl", "a") as gaps:
    while time.time() < UNTIL:
        try:
            rows = read(tokens)
            if down_since:
                fast_until = time.time() + 1800      # the half hour after the books come back, read every 5 seconds
                print("books back after", int(time.time() - down_since), "s", flush=True)
                down_since = None
            for row in rows:
                books.write(json.dumps(row) + "\n")
            books.flush()
        except Exception as error:  # the stop itself: note it and keep asking
            down_since = down_since or time.time()
            gaps.write(json.dumps([round(time.time(), 1), type(error).__name__, str(error)[:120]]) + "\n")
            gaps.flush()
        time.sleep(5 if time.time() < fast_until or down_since else 20)
print("done", flush=True)
