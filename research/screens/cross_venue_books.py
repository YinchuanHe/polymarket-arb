"""Idea 35, step 2: both venues' prices for every matched pair, read again and again.
Usage: cross_venue_books.py PAIRS OUT HOURS

PAIRS is cross_venue_match.py's pairs.json, read again whenever the file changes. Public endpoints only: no key, no
orders. Plan: research/cross_venue/PLAN.txt.

Polymarket US's public gateway sits behind Cloudflare. Its per-market endpoints (book, bbo) refuse more than about
5 calls in 10 seconds from one address; its market listing takes about one call a second and gives the best YES bid
and ask (no sizes) of up to 100 named markets per call. Listings are cached for 30 seconds unless the query is new,
so every call carries a fresh parameter. Hence two loops:

  Tops, about every 20 seconds: games from 12 hours before the start to 5 hours after it, plus a rotating slice of
  the other pairs. 100 pairs at a time: one listing call and one polymarket.com /books call, run together and each
  stamped. A line ("k":"t") is written when a pair's prices change, and at least every 5 minutes.
  Depth, one pair every 3 seconds: both full books, read together. Three reads in four go to the pair whose tops
  cross by the most before fees (one venue's bid above the other's ask), skipping pairs read in the last 20
  seconds; the fourth, and any read with no crossing to check, goes to a game pair drawn at random (a census, so
  the report can tell how many crossings the tops loop misses). Lines are "k":"d", with "why" "x" or "c".

Fields: t (time of the polymarket.com read), du (US read time minus t), u (US market), m (polymarket.com market);
tops ub/ua (US best YES bid and ask), pb/pa and pbs/pas (polymarket.com best bid and ask and their sizes); depth
uB/uA/pB/pA, the first 10 levels as [price, size], and st, the US market state when it is not open.
"""

import json
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import requests

US = "https://gateway.polymarket.us/v1"
PM_BOOKS = "https://clob.polymarket.com/books"
LIST_GAP, BOOK_GAP = 1.2, 3.0  # seconds between Polymarket US listing calls, and between per-market calls
CHUNK, COLD_SLICE, SWEEP_MIN = 100, 400, 20.0
LEVELS, HEARTBEAT, REREAD, RESTING = 10, 300.0, 20.0, 300.0  # a crossing paying under $0.50 waits RESTING seconds
US_TAKER, CAP = 0.0695, 500.0
HOUR = 3600


class Pace:
    """At most one call per gap seconds, and a pause when the venue says to wait."""

    def __init__(self, gap):
        self.gap, self.next, self.lock = gap, 0.0, threading.Lock()

    def wait(self):
        with self.lock:
            now = time.monotonic()
            start = max(self.next, now)
            self.next = start + self.gap
        time.sleep(max(0.0, start - now))

    def back_off(self, seconds):
        with self.lock:
            self.next = max(self.next, time.monotonic() + seconds)


local = threading.local()


def session():
    if not hasattr(local, "s"):
        local.s = requests.Session()
    return local.s


def get_us(path, params, pace, errors, waited=False):
    """A Polymarket US call. waited: the caller has already taken this call's slot, so both venues fire together."""
    for attempt in range(3):
        if attempt or not waited:
            pace.wait()
        try:
            r = session().get(f"{US}{path}", params=params, timeout=20)
            if r.status_code == 200:
                return time.time(), r.json()
            errors[f"us {r.status_code}"] = errors.get(f"us {r.status_code}", 0) + 1
            if r.status_code == 429:
                pace.back_off(float(r.headers.get("Retry-After") or 10))
            elif r.status_code == 404:
                break
        except (requests.RequestException, ValueError):
            errors["us error"] = errors.get("us error", 0) + 1
    return time.time(), None


def pm_books(tokens, errors):
    for attempt in range(3):
        try:
            r = session().post(PM_BOOKS, json=[{"token_id": t} for t in tokens], timeout=20)
            if r.status_code == 200:
                return time.time(), {b.get("asset_id"): b for b in r.json()}
            errors[f"pm {r.status_code}"] = errors.get(f"pm {r.status_code}", 0) + 1
        except (requests.RequestException, ValueError):
            errors["pm error"] = errors.get("pm error", 0) + 1
        time.sleep(1 + attempt)
    return time.time(), {}


def locked(bids, asks, bid_fee, ask_fee, cap=CAP):
    """Buy YES up the asks on one venue and NO against the bids on the other while each further share still pays
    after both taker fees (fee(p) = rate x p(1-p)), at most cap dollars a leg. Returns (profit, shares)."""
    i = j = 0
    used_a = used_b = profit = shares = spent_yes = spent_no = 0.0
    while i < len(asks) and j < len(bids):
        (a, size_a), (b, size_b) = asks[i], bids[j]
        edge = b - a - ask_fee * a * (1 - a) - bid_fee * b * (1 - b)
        if edge <= 0:
            break
        q = min(size_a - used_a, size_b - used_b, (cap - spent_yes) / a if a > 0 else cap, (cap - spent_no) / (1 - b) if b < 1 else cap)
        if q <= 1e-9:
            break
        profit, shares, spent_yes, spent_no = profit + q * edge, shares + q, spent_yes + q * a, spent_no + q * (1 - b)
        used_a, used_b = used_a + q, used_b + q
        if used_a >= size_a - 1e-9:
            i, used_a = i + 1, 0.0
        if used_b >= size_b - 1e-9:
            j, used_b = j + 1, 0.0
    return profit, shares


def ladder(levels, price, size, high_first):
    rows = sorted(((float(price(x)), float(size(x))) for x in levels or []), key=lambda l: -l[0] if high_first else l[0])
    return [[round(p, 4), round(q, 2)] for p, q in rows if q > 0]


def pm_ladders(book):
    return (ladder(book.get("bids"), lambda x: x["price"], lambda x: x["size"], True),
            ladder(book.get("asks"), lambda x: x["price"], lambda x: x["size"], False))


def quote(m, name):
    q = m.get(name)
    return round(float(q["value"]), 4) if q and q.get("value") is not None else None


def end_time(pair):
    try:
        return datetime.fromisoformat((pair.get("us_end") or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return float("inf")


class Collector:
    def __init__(self, pairs_path, out_path, hours):
        self.pairs_path, self.stop = Path(pairs_path), time.time() + float(hours) * HOUR
        self.out, self.lock = open(out_path, "a"), threading.Lock()
        self.list_pace, self.book_pace = Pace(LIST_GAP), Pace(BOOK_GAP)
        self.mtime, self.pairs, self.closed, self.last = None, [], {}, {}
        self.crossing, self.next_read, self.hot = {}, {}, []
        self.errors, self.depth_reads, self.paying = {}, 0, 0

    def write(self, line):
        with self.lock:
            self.out.write(json.dumps(line, separators=(",", ":")) + "\n")
            self.out.flush()

    def load(self):
        mtime = self.pairs_path.stat().st_mtime
        if mtime != self.mtime:
            self.mtime, self.pairs = mtime, json.loads(self.pairs_path.read_text())
            print(f"{time.strftime('%H:%M:%S')} loaded {len(self.pairs)} pairs", flush=True)

    def tops(self, pool):
        cursor, sweep = 0, 0
        while time.time() < self.stop:
            started = now = time.time()
            self.load()
            pairs = [p for p in self.pairs if self.closed.get(p["us_slug"], 0) < now]
            hot = [p for p in pairs if "start" in p and p["start"] - 12 * HOUR <= now <= p["start"] + 5 * HOUR]
            ids = {id(p) for p in hot}
            cold = [p for p in pairs if id(p) not in ids and (p["start"] > now if "start" in p else end_time(p) > now)]
            cursor = cursor % len(cold) if cold else 0
            batch = hot + (cold + cold)[cursor:cursor + min(COLD_SLICE, len(cold))]
            cursor += COLD_SLICE
            self.hot = hot
            crossing, written, read = {}, 0, 0
            for i in range(0, len(batch), CHUNK):
                chunk = batch[i:i + CHUNK]
                params = [("slug", p["us_slug"]) for p in chunk] + [("limit", len(chunk)), ("_", f"{time.time():.3f}")]
                self.list_pace.wait()
                pm_job = pool.submit(pm_books, [p["pm_token"] for p in chunk], self.errors)
                t_us, listing = get_us("/markets", params, self.list_pace, self.errors, waited=True)
                t_pm, books = pm_job.result()
                markets = {m.get("slug"): m for m in (listing or {}).get("markets") or []}
                for pair in chunk:
                    m, book = markets.get(pair["us_slug"]), books.get(pair["pm_token"])
                    if m is None or book is None:
                        continue
                    if m.get("closed") or not m.get("active", True):
                        self.closed[pair["us_slug"]] = time.time() + HOUR
                        continue
                    read += 1
                    pb, pa = pm_ladders(book)
                    line = {"k": "t", "t": round(t_pm, 2), "du": round(t_us - t_pm, 2), "u": pair["us_slug"], "m": pair["pm_market"],
                            "ub": quote(m, "bestBidQuote"), "ua": quote(m, "bestAskQuote"),
                            "pb": pb[0][0] if pb else None, "pbs": pb[0][1] if pb else None,
                            "pa": pa[0][0] if pa else None, "pas": pa[0][1] if pa else None}
                    gaps = [line["pb"] - line["ua"] if line["pb"] is not None and line["ua"] is not None else -1,
                            line["ub"] - line["pa"] if line["ub"] is not None and line["pa"] is not None else -1]
                    if max(gaps) > 0:
                        crossing[pair["us_slug"]] = (max(gaps), pair)
                    key = tuple(line[f] for f in ("ub", "ua", "pb", "pa", "pbs", "pas"))
                    seen = self.last.get(pair["us_slug"])
                    if seen is None or seen[0] != key or line["t"] - seen[1] >= HEARTBEAT:
                        self.last[pair["us_slug"]] = (key, line["t"])
                        self.write(line)
                        written += 1
            self.crossing = crossing
            sweep += 1
            print(f"{time.strftime('%H:%M:%S')} sweep {sweep}: hot {len(hot)} cold {len(cold)} read {read} written {written} "
                  f"crossed {len(crossing)} depth reads {self.depth_reads} paying {self.paying} in {time.time() - started:.0f}s errors {self.errors}", flush=True)
            time.sleep(max(0.0, SWEEP_MIN - (time.time() - started)))

    def depth(self, pool):
        n = 0
        while time.time() < self.stop:
            now, pair, why = time.time(), None, "c"
            if n % 4 != 3:
                ready = [(gap, p) for gap, p in self.crossing.values() if now >= self.next_read.get(p["us_slug"], 0)]
                if ready:
                    pair, why = max(ready, key=lambda gp: gp[0])[1], "x"
            if pair is None:
                if not self.hot:
                    time.sleep(1)
                    continue
                pair = random.choice(self.hot)
            n += 1
            self.next_read[pair["us_slug"]] = now + REREAD
            self.book_pace.wait()
            pm_job = pool.submit(pm_books, [pair["pm_token"]], self.errors)
            t_us, data = get_us(f"/markets/{pair['us_slug']}/book", None, self.book_pace, self.errors, waited=True)
            t_pm, books = pm_job.result()
            book, us = books.get(pair["pm_token"]), (data or {}).get("marketData")
            if us is None or book is None:
                continue
            pb, pa = pm_ladders(book)
            line = {"k": "d", "why": why, "t": round(t_pm, 2), "du": round(t_us - t_pm, 2), "u": pair["us_slug"], "m": pair["pm_market"],
                    "uB": ladder(us.get("bids"), lambda x: x["px"]["value"], lambda x: x["qty"], True)[:LEVELS],
                    "uA": ladder(us.get("offers"), lambda x: x["px"]["value"], lambda x: x["qty"], False)[:LEVELS],
                    "pB": pb[:LEVELS], "pA": pa[:LEVELS]}
            if us.get("state") not in (None, "MARKET_STATE_OPEN"):
                line["st"] = us.get("state")
            self.write(line)
            self.depth_reads += 1
            us_fee, pm_fee = pair.get("us_fee", US_TAKER), pair["pm_fee"]
            best = max(locked(line["pB"], line["uA"], pm_fee, us_fee)[0], locked(line["uB"], line["pA"], us_fee, pm_fee)[0])
            self.paying += best > 0
            self.next_read[pair["us_slug"]] = now + (REREAD if best >= 0.5 else RESTING)

    def run(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            reader = threading.Thread(target=self.depth, args=(pool,), daemon=True)
            reader.start()
            self.tops(pool)
            reader.join(timeout=30)


if __name__ == "__main__":
    Collector(*sys.argv[1:4]).run()
