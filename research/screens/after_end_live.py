"""Screen: around the end of 5-minute "Up or Down" markets, what rests on the book of each side?
Usage: after_end_live.py OUTDIR MINUTES [COINS]   then   after_end_live.py OUTDIR report

Reads both books of each coin's market at fixed seconds before and after its end and writes one row a read to
OUTDIR/ends.jsonl: for each side the best bid and ask, the shares bid at 0.99 or more, the shares offered at 0.99 or
less, and the top three bid levels. Public endpoints only; it sends no orders."""
import collections
import json
import statistics
import sys
import time

import requests

OUT = sys.argv[1]
GAMMA, CLOB = "https://gamma-api.polymarket.com", "https://clob.polymarket.com"
AT = (-10, -3, 1, 3, 6, 10, 20, 30, 45, 90)  # seconds from the end


def market(session, slug):
    try:
        m = session.get(GAMMA + "/events", params={"slug": slug}, timeout=10).json()[0]["markets"][0]
        return json.loads(m["clobTokenIds"])
    except Exception:
        return None


def read(session, tokens):
    """{token: (best bid, best ask, shares bid at 0.99+, shares offered at 0.99 or less, top three bids)}"""
    try:
        rows = session.post(CLOB + "/books", json=[{"token_id": t} for t in tokens], timeout=5).json()
    except Exception:
        return {}
    out = {}
    for b in rows:
        bids = sorted(((float(x["price"]), float(x["size"])) for x in b.get("bids") or [] if float(x["size"]) > 0), reverse=True)
        asks = sorted((float(x["price"]), float(x["size"])) for x in b.get("asks") or [] if float(x["size"]) > 0)
        out[b["asset_id"]] = (bids[0][0] if bids else None, asks[0][0] if asks else None, round(sum(s for p, s in bids if p >= 0.99), 1),
                              round(sum(s for p, s in asks if p <= 0.99), 1), bids[:3])
    return out


def record():
    minutes, coins = float(sys.argv[2]), (sys.argv[3] if len(sys.argv) > 3 else "btc,eth,sol,xrp").split(",")
    session, stop = requests.Session(), time.time() + minutes * 60
    while time.time() < stop:
        end = (int(time.time()) // 300 + 1) * 300
        if end + AT[0] - time.time() < 8:  # too close to this end to look the markets up: take the next one
            end += 300
        tokens = {coin: market(session, f"{coin}-updown-5m-{end - 300}") for coin in coins}
        tokens = {coin: t for coin, t in tokens.items() if t}
        flat = [t for pair in tokens.values() for t in pair]
        for at in AT:
            time.sleep(max(0.0, end + at - time.time()))
            sent = time.time()
            books = read(session, flat)
            with open(OUT + "/ends.jsonl", "a") as f:
                for coin, (up, down) in tokens.items():
                    if up in books and down in books:
                        f.write(json.dumps({"end": end, "coin": coin, "at": at, "sent": round(sent - end, 2), "up": books[up], "down": books[down]}) + "\n")


def report():
    rows = [json.loads(line) for line in open(OUT + "/ends.jsonl")]
    ends = collections.defaultdict(dict)
    for r in rows:
        ends[(r["coin"], r["end"])][r["at"]] = r
    print(f"{len(ends)} market ends, {len(rows)} reads. The winner is taken to be the side bid at 0.90 or more one to ten seconds after the end.")
    table = collections.defaultdict(list)
    for (coin, end), reads in sorted(ends.items()):
        side = next((s for at in (1, 3, 6, 10) if at in reads for s in ("up", "down") if (reads[at][s][0] or 0) >= 0.90), None)
        if side is None:
            print(f"  {coin} {end}: no side bid at 0.90 after the end (a close finish, or no read)")
            continue
        for at, r in sorted(reads.items()):
            bid, ask, bid99, ask99, top = r[side]
            table[(coin, at)].append((bid99, ask99, bid or 0, ask))
    print("coin  seconds from end  ends | shares bid at 0.99+ for the winner: median (lowest, highest) | ends with the winner offered at 0.99 or less, median shares there | ends with any bid left")
    for (coin, at), v in sorted(table.items()):
        offered = [x[1] for x in v if x[1] > 0]
        print(f"{coin:<5} {at:>6}           {len(v):>4} | {statistics.median(x[0] for x in v):>9,.0f} ({min(x[0] for x in v):,.0f}, {max(x[0] for x in v):,.0f}) | "
              f"{len(offered):>3} {statistics.median(offered) if offered else 0:>8,.0f} | {sum(x[2] > 0 for x in v):>3}")


if __name__ == "__main__":
    report() if sys.argv[2] == "report" else record()
