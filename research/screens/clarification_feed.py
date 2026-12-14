"""Screen (idea 50): is a clarification note public in the feed before it is posted to the market?
Usage: clarification_feed.py OUTDIR UNTIL_UNIX

Polls Gamma /market-clarifications (newest 100 by creation time) every 10 seconds until UNTIL_UNIX and writes one row
to seen.jsonl the first time a note's id is seen, and again each time its state changes: when we saw it, its state,
createdAt, scheduledFor, txTimestamp, clearBook, market id and the first 80 characters of the text.
A note seen before its txTimestamp, or in a state other than "success", was readable before the book was cleared.
Notes already in the feed at the start are written with first=0 and tell nothing. Read requests only.
"""
import json
import sys
import time

import requests

OUT, UNTIL = sys.argv[1], int(sys.argv[2])
s = requests.Session()
s.headers["User-Agent"] = "research-screen/0.1"
state, first = {}, True
with open(f"{OUT}/seen.jsonl", "a") as out:
    while time.time() < UNTIL:
        try:
            rows = s.get("https://gamma-api.polymarket.com/market-clarifications", timeout=20,
                         params={"order": "createdAt", "ascending": "false", "limit": 100, "_": int(time.time())}).json()
            for r in rows:
                if state.get(r["id"]) != r.get("state"):
                    state[r["id"]] = r.get("state")
                    out.write(json.dumps({"seen": round(time.time(), 1), "first": int(not first), "id": r["id"], "state": r.get("state"),
                                          "createdAt": r.get("createdAt"), "scheduledFor": r.get("scheduledFor"), "txTimestamp": r.get("txTimestamp"),
                                          "clearBook": r.get("clearBook"), "market": r.get("marketId"), "text": (r.get("content") or "")[:80]}) + "\n")
            out.flush()
            first = False
        except Exception:  # a failed read is skipped; the next one is ten seconds away
            pass
        time.sleep(10)
