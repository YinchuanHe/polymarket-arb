"""Screen (idea 85): do takers overpay in the first hours of a new market, so that a maker who quotes new listings keeps more?
Usage: first_hours.py OUTDIR [FROM=2026-12-08] [TO=2026-12-24] [MIN_VOLUME=5000] [MAX_MARKETS=1500]
Reads public Gamma /markets (markets whose start date is in the range), the Data API /v2/trades (taker fills, paged back to
the first trade; a market whose first trade is not reached in PAGES pages is left out) and /v2/prices-history (hourly
midpoints of the first outcome). Read requests only; no wallet is read into any file.

Left out: games (anything with a game start time), crypto "up or down" markets, and markets that lived under four days.
Everything is in terms of the first outcome. sign = +1 when the taker ended up long it (bought it, or sold the other).
Maker markout of a fill at price P = sign x (P - the midpoint 24 hours later): above zero, the taker paid more than the
market was worth a day later. The taker's fee is not in it. Age = hours since the market's first trade.
Two means: by dollars, and by market (the mean of each market's dollar-weighted markout in the cell). Clusters: events."""
import sys, json, gzip, os, re, time, math, bisect, collections, statistics, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import requests

OUT = sys.argv[1]; FROM = sys.argv[2] if len(sys.argv) > 2 else "2026-12-08"; TO = sys.argv[3] if len(sys.argv) > 3 else "2026-12-24"
MINV = float(sys.argv[4]) if len(sys.argv) > 4 else 5000; MAXM = int(sys.argv[5]) if len(sys.argv) > 5 else 1500
G, D, PAGES = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com/v2", 40
HEAD = {"User-Agent": "research-screen/0.1"}; os.makedirs(OUT + "/tape", exist_ok=True)
AGES = [("0-1 h", 0, 1), ("1-6 h", 1, 6), ("6-24 h", 6, 24), ("24-72 h", 24, 72)]


def get(url, params):
    for a in range(5):
        try:
            r = requests.get(url, params=params, timeout=40, headers=HEAD)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + a)
    return None


def ts(x): return dt.datetime.fromisoformat(x.replace("Z", "+00:00")).timestamp()


def markets():
    path = OUT + "/markets.json"
    if os.path.exists(path): return json.load(open(path))
    out, off = [], 0
    while True:
        d = get(G + "/markets", {"start_date_min": FROM + "T00:00:00Z", "start_date_max": TO + "T00:00:00Z", "volume_num_min": MINV, "limit": 100, "offset": off,
                                 "order": "startDate", "ascending": "true"}) or []
        for m in d:
            ev = (m.get("events") or [{}])[0]; slug = m.get("slug") or ""
            if m.get("gameStartTime") or re.search(r"up-or-down|updown", slug): continue
            try: start, end = ts(m["startDate"]), ts(m["endDate"]); toks = json.loads(m["clobTokenIds"])
            except Exception: continue
            if end - start < 4 * 86400: continue
            out.append({"cond": m["conditionId"], "slug": slug, "event": ev.get("slug") or slug, "start": start, "end": end, "token": toks[0],
                        "volume": float(m.get("volumeNum") or 0), "neg_risk": bool(m.get("negRisk"))})
        if len(d) < 100: break                     # Gamma gives 100 markets a page at most
        off += 100
    json.dump(out, open(path, "w")); return out


def tape(m):
    path = f"{OUT}/tape/{m['cond']}.json.gz"
    if os.path.exists(path): return json.load(gzip.open(path, "rt"))
    fills, cursor, reached = [], None, False
    for _ in range(PAGES):
        j = get(D + "/trades", {"condition": m["cond"], "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})})
        if j is None: return None
        d = j.get("data") or []
        fills += [[x["timestamp"], x["price"], x["size"], x.get("outcome_index"), 1 if x["side"] == "BUY" else 0] for x in d]
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not d or not cursor: reached = True; break
    out = None
    if reached and fills:
        first = min(x[0] for x in fills); keep = [x for x in fills if x[0] <= first + 72 * 3600]
        h = get(D + "/prices-history", {"token_id": m["token"], "interval": "max", "bucket_seconds": 3600}) or {}
        mids = sorted((int(x["timestamp"]), float(x["price"])) for x in (h.get("data") or []) if int(x["timestamp"]) <= first + 100 * 3600)
        out = {"first": first, "fills": keep, "mids": mids}
    with gzip.open(path + ".part", "wt") as f: json.dump(out, f)
    os.replace(path + ".part", path)
    return out


ms = markets(); ms.sort(key=lambda m: m["cond"]); ms = ms[:MAXM]
print(f"markets that started {FROM} to {TO} with ${MINV:,.0f} or more traded, games and up-or-down left out: {len(ms)}", flush=True)
with ThreadPoolExecutor(16) as ex: tapes = list(ex.map(tape, ms))

cells = collections.defaultdict(dict); used = missed = 0
for m, t in zip(ms, tapes):
    if not t: missed += 1; continue
    used += 1; times = [x[0] for x in t["mids"]]
    for when, price, size, idx, buy in t["fills"]:
        if idx not in (0, 1): continue
        i = bisect.bisect_right(times, when + 24 * 3600) - 1
        if i < 0 or times[i] < when + 22 * 3600: continue           # no midpoint a day later
        sign = 1 if (idx == 0) == bool(buy) else -1; p = price if idx == 0 else 1 - price
        age = (when - t["first"]) / 3600; cell = next((a for a, lo, hi in AGES if lo <= age < hi), None)
        if cell is None: continue
        usd = size * price; mk = sign * (p - t["mids"][i][1])
        for key in ((cell, "all"), (cell, "under $100" if usd < 100 else "$100 or more"), (cell, "0.10-0.90" if 0.10 <= p <= 0.90 else "tails")):
            a = cells[key].setdefault(m["cond"], [0.0, 0.0, m["event"]]); a[0] += size * mk; a[1] += size


def stats(cell):
    ev = collections.defaultdict(lambda: [0.0, 0.0, 0.0, 0])
    for g, sh, e in cell.values(): v = ev[e]; v[0] += g; v[1] += sh; v[2] += g / sh; v[3] += 1
    k, n = len(ev), len(cell)
    if k < 8: return None
    shares = sum(v[1] for v in ev.values()); m = sum(v[0] for v in ev.values()) / shares
    se = math.sqrt(k / (k - 1) * sum((v[0] - m * v[1]) ** 2 for v in ev.values())) / shares
    q = sum(v[2] for v in ev.values()) / n; sq = math.sqrt(k / (k - 1) * sum((v[2] - q * v[3]) ** 2 for v in ev.values())) / n
    return n, k, shares, sum(v[0] for v in ev.values()), 100 * m, m / se if se else 0, 100 * q, q / sq if sq else 0


out = [f"Maker markout to the midpoint a day later, by age of the market at the fill. {used} markets used, {missed} left out (first trade not reached in {PAGES} pages, or no trades).", "",
       f"{'age':8} {'fills':13} {'mkts':>5} {'evts':>5} {'shares':>12} {'makers $':>10} | {'by $ c/sh':>9} {'t':>6} | {'by mkt c/sh':>11} {'t':>6}"]
for kind in ("all", "under $100", "$100 or more", "0.10-0.90", "tails"):
    for a, _, _ in AGES:
        x = stats(cells.get((a, kind), {}))
        if x: out.append(f"{a:8} {kind:13} {x[0]:5d} {x[1]:5d} {x[2]:12,.0f} {x[3]:+10,.0f} | {x[4]:+9.2f} {x[5]:+6.2f} | {x[6]:+11.2f} {x[7]:+6.2f}")
    out.append("")
open(OUT + "/first_hours.txt", "w").write("\n".join(out) + "\n"); print("\n".join(out))
