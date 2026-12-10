"""Screen: record the books of the 5- and 15-minute "Up or Down" markets of four coins side by side, with Binance's
price, every two seconds. Usage: updown_live.py OUTDIR MINUTES

Writes OUTDIR/live.jsonl: one line per read, {"t": time, "px": {coin: Binance price}, "m": {slug: [seconds left,
up bid, up ask, size at the up ask, down bid, down ask, size at the down ask]}}, and OUTDIR/meta.json: for every
market seen, its tokens, start, window and the reference price ("price to beat") once Polymarket publishes it.
"""
import json
import sys
import time

import requests

OUT, MINUTES = sys.argv[1], float(sys.argv[2])
COINS, WINDOWS = ("btc", "eth", "sol", "xrp"), (300, 900)
GAMMA, CLOB = "https://gamma-api.polymarket.com/events", "https://clob.polymarket.com/books"
BINANCE = "https://data-api.binance.vision/api/v3/ticker/price"
session = requests.Session()
session.headers["User-Agent"] = "research-screen/0.1"
meta = {}


def event(slug):
    """A market's tokens and reference price; None until Gamma lists it. The extra parameter gets past the cache."""
    try:
        found = session.get(GAMMA, params={"slug": slug, "_": int(time.time())}, timeout=10).json()
        market = found[0]["markets"][0]
        up, down = json.loads(market["clobTokenIds"])
        return {"up": up, "down": down, "beat": (found[0].get("eventMetadata") or {}).get("priceToBeat"),
                "rate": (market.get("feeSchedule") or {}).get("rate")}
    except Exception:
        return None


def current(now):
    """The markets open now, fetching each once and asking again for the reference price until it is there."""
    slugs = []
    for coin in COINS:
        for window in WINDOWS:
            start = int(now) - int(now) % window
            slug = f"{coin}-updown-{window // 60}m-{start}"
            known = meta.get(slug)
            due = known is None or (known["beat"] is None and now - start > 20 and now - known["asked"] > 20)
            if due:
                got = event(slug)
                if got:
                    meta[slug] = {**got, "start": start, "window": window, "asked": now}
                elif known:
                    known["asked"] = now
            if slug in meta:
                slugs.append(slug)
    return slugs


def best(book):
    """Best bid, best ask and the size at the best ask of one token's book."""
    bids = [float(level["price"]) for level in book.get("bids") or []]
    asks = [(float(level["price"]), float(level["size"])) for level in book.get("asks") or []]
    ask = min(asks) if asks else (None, 0.0)
    return max(bids) if bids else None, ask[0], ask[1]


def main():
    end = time.time() + 60 * MINUTES
    with open(f"{OUT}/live.jsonl", "a") as log:
        while time.time() < end:
            began = time.time()
            try:
                slugs = current(began)
                tokens = [meta[s][side] for s in slugs for side in ("up", "down")]
                books = {b["asset_id"]: b for b in session.post(CLOB, json=[{"token_id": t} for t in tokens], timeout=10).json()}
                prices = session.get(BINANCE, params={"symbols": json.dumps([c.upper() + "USDT" for c in COINS], separators=(",", ":"))},
                                     timeout=10).json()
                row = {"t": round(time.time(), 2), "px": {p["symbol"][:3].lower(): float(p["price"]) for p in prices}, "m": {}}
                for slug in slugs:
                    m = meta[slug]
                    if m["up"] in books and m["down"] in books:
                        row["m"][slug] = [round(m["start"] + m["window"] - row["t"], 1), *best(books[m["up"]]), *best(books[m["down"]])]
                log.write(json.dumps(row) + "\n")
                log.flush()
            except Exception as error:  # a failed read is a gap in the record, not a reason to stop
                print(time.strftime("%H:%M:%S"), type(error).__name__, error, flush=True)
            if int(began) % 60 < 2:
                json.dump(meta, open(f"{OUT}/meta.json", "w"))
            time.sleep(max(0.0, 2.0 - (time.time() - began)))
    json.dump(meta, open(f"{OUT}/meta.json", "w"))


if __name__ == "__main__":
    main()
