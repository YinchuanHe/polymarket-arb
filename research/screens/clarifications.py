"""Screen (idea 50): do prices move after Polymarket posts a clarification, and can a reader of the note trade first?
Reads public Gamma /market-clarifications (the timestamped feed of notes) and /markets, and the public Data API
/v2/prices-history (midpoints) and /v2/trades (taker fills). Read requests only; wallets are counted, never written.

  clarifications.py OUTDIR feed [DAYS]   the notes of the last DAYS (default 60) -> feed.json, and what the feed carries
  clarifications.py OUTDIR prices        midpoints and the first 10 minutes of the tape around each sampled note -> sample.json
  clarifications.py OUTDIR report        the numbers -> report.txt
  clarifications.py OUTDIR seconds       for sampled markets that moved over 5c in a day: fills by seconds since the note -> seconds.txt

A note is one text; it is often posted to many markets at once. The sample is every market of a note posted to 30
markets or fewer and 10 random markets (seed 0) of a larger one. Note time t0 = txTimestamp (the on-chain post).
Midpoints: "before" is the last bucket that ended before t0; 5 minutes, 1 hour and 1 day are the first bucket at or
after t0+300, t0+3600 and the last at or before t0+86400. Buckets are 60 s where the API still has them, else 300 s.
The tape is read newest first, at most PAGES pages of 500 taker fills; older notes on busy markets are not reached."""
import sys, json, time, random, statistics, collections, datetime as dt, requests
from concurrent.futures import ThreadPoolExecutor
OUT, MODE = sys.argv[1], sys.argv[2]
G, DATA, PAGES = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com/v2", 6
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"

def get(url, params):
    for a in range(4):
        try:
            r = s.get(url, params=params, timeout=60)
            if r.status_code == 200: return r.json()
            if r.status_code in (400, 404, 410): return None
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None
def ts(x): return dt.datetime.fromisoformat(x.replace("Z", "+00:00")).timestamp()

if MODE == "feed":
    days = int(sys.argv[3]) if len(sys.argv) > 3 else 60
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime("%Y-%m-%d"); rows = []
    while True:
        page = get(G + "/market-clarifications", {"limit": 100, "offset": len(rows), "order": "createdAt", "ascending": "false"}) or []
        rows += page
        if not page or page[-1]["createdAt"] < since: break
    rows = [r for r in rows if r["createdAt"] >= since]; json.dump(rows, open(f"{OUT}/feed.json", "w"))
    notes = collections.Counter(r["content"] for r in rows); lag = sorted(ts(r["txTimestamp"]) - ts(r["createdAt"]) for r in rows if r.get("txTimestamp"))
    print("fields", sorted(rows[0])); print("rows", len(rows), "since", since, "markets", len({r["marketId"] for r in rows}), "events", len({r["eventId"] for r in rows}),
          "distinct texts", len(notes), "texts on 30 markets or fewer", sum(v <= 30 for v in notes.values()))
    print("states", dict(collections.Counter(r["state"] for r in rows)), "clearBook", dict(collections.Counter(r["clearBook"] for r in rows)),
          "rows without txTimestamp", sum(not r.get("txTimestamp") for r in rows))
    print("seconds from createdAt to txTimestamp: median", round(statistics.median(lag)), "95th", round(lag[int(len(lag) * .95)]), "max", round(lag[-1]),
          "| rows created over 10 minutes before the post", sum(x > 600 for x in lag), "in", len({r["content"] for r in rows if r.get("txTimestamp") and ts(r["txTimestamp"]) - ts(r["createdAt"]) > 600}), "texts")

elif MODE == "prices":
    rows = json.load(open(f"{OUT}/feed.json")); by = collections.defaultdict(list); rng = random.Random(0)
    for r in rows: by[r["content"]].append(r)
    sample = [r for g in by.values() for r in (g if len(g) <= 30 else rng.sample(g, 10)) if r.get("txTimestamp")]
    ids, mk = sorted({r["marketId"] for r in sample}), {}
    for i in range(0, len(ids), 20):
        for closed in ("false", "true"):
            for m in get(G + "/markets", [("id", k) for k in ids[i:i + 20]] + [("limit", 100), ("closed", closed)]) or []: mk[int(m["id"])] = m
    print("sampled rows", len(sample), "markets found", len(mk), flush=True)
    def one(r):
        m = mk.get(r["marketId"]); t0 = ts(r["txTimestamp"])
        if not m or not m.get("clobTokenIds"): return None
        tok = json.loads(m["clobTokenIds"])[0]; h = []
        for extra in ({"bucket_seconds": 60}, {}):
            h = (get(DATA + "/prices-history", {"token_id": tok, "start": int(t0) - 3600, "end": int(t0) + 86400, "limit": 5000, **extra}) or {}).get("data") or []
            if h: break
        h = sorted((x["timestamp"], x["price"], x.get("resolution_seconds") or 0) for x in h)
        before = [p for t, p, res in h if t + res <= t0]; at = lambda d: next((p for t, p, _ in h if t >= t0 + d), None)
        day = [p for t, p, _ in h if t0 + 3600 < t <= t0 + 86400]
        row = {"id": r["id"], "note": r["content"][:300], "market": m["slug"], "event": r["eventId"], "t0": t0, "early": t0 - ts(r["createdAt"]), "clearBook": r["clearBook"],
               "volume": float(m.get("volume") or 0), "res": h[0][2] if h else None, "pre": before[-1] if before else None, "p5": at(300), "p60": at(3600), "p1d": day[-1] if day else None}
        fills, cursor, reached = [], None, False                 # taker fills from 10 minutes before the note to 10 minutes after it
        for _ in range(PAGES):
            j = get(DATA + "/trades", {"condition": m["conditionId"], "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})}) or {}
            d = j.get("data") or []; fills += [x for x in d if t0 - 600 <= x["timestamp"] <= t0 + 600]
            cursor = (j.get("pagination") or {}).get("next_cursor")
            if not d or d[-1]["timestamp"] < t0 - 600 or not cursor: reached = True; break
        yes = lambda x: x["price"] if x.get("outcome_index") == 0 else 1 - x["price"]
        after = [x for x in fills if x["timestamp"] >= t0]; usd = sum(x["size"] * x["price"] for x in after)
        row.update(tape_reached=reached, usd10=usd, usd_before10=sum(x["size"] * x["price"] for x in fills if x["timestamp"] < t0), fills10=len(after),
                   wallets10=len({x.get("proxy_wallet") for x in after}), vwap10=sum(x["size"] * yes(x) for x in after) / sum(x["size"] for x in after) if after else None)
        return row
    with ThreadPoolExecutor(8) as ex: out = [x for x in ex.map(one, sample) if x]
    json.dump(out, open(f"{OUT}/sample.json", "w")); print("rows written", len(out))

elif MODE == "report":
    rows = json.load(open(f"{OUT}/sample.json")); lines = []
    def say(*a): lines.append(" ".join(str(x) for x in a)); print(lines[-1])
    priced = [r for r in rows if r["pre"] is not None and 0.02 < r["pre"] < 0.98]      # a market already at 0 or 1 has nothing left to move
    say("sampled markets", len(rows), "texts", len({r["note"] for r in rows}), "| with a midpoint before the note", sum(r["pre"] is not None for r in rows),
        "| of those priced between 2c and 98c", len(priced), "in", len({r["note"] for r in priced}), "texts,", len({r["event"] for r in priced}), "events")
    for name, key in (("5 minutes", "p5"), ("1 hour", "p60"), ("1 day", "p1d")):
        mv = sorted(abs(r[key] - r["pre"]) for r in priced if r[key] is not None)
        if mv: say(f"midpoint move after {name}: n {len(mv)}, median {statistics.median(mv):.3f}, 75th {mv[int(len(mv) * .75)]:.3f}, 90th {mv[int(len(mv) * .9)]:.3f}, "
                   f"over 5c {sum(x > .05 for x in mv)} ({sum(x > .05 for x in mv) / len(mv):.0%}), over 20c {sum(x > .2 for x in mv)}")
    per = collections.defaultdict(list)
    for r in priced:
        if r["p1d"] is not None: per[r["note"]].append(abs(r["p1d"] - r["pre"]))
    say("texts whose largest sampled 1-day move is over 5c:", sum(max(v) > .05 for v in per.values()), "of", len(per))
    tape = [r for r in priced if r["tape_reached"]]; traded = [r for r in tape if r["usd10"] > 0]
    say("tape reached back to the note for", len(tape), "of", len(priced), "| with a taker fill in the first 10 minutes", len(traded),
        "| dollars in those 10 minutes: total", round(sum(r["usd10"] for r in traded)), "median", round(statistics.median([r["usd10"] for r in traded] or [0])),
        "| dollars in the 10 minutes before: total", round(sum(r["usd_before10"] for r in tape)))
    edge = [(r, (r["p1d"] - r["vwap10"]) * (1 if r["p1d"] > r["pre"] else -1)) for r in traded if r["p1d"] is not None and abs(r["p1d"] - r["pre"]) > .05]
    say("moved over 5c in a day and traded in the first 10 minutes:", len(edge), "markets, $", round(sum(r["usd10"] for r, _ in edge)), "traded;",
        "cents a share left between that 10-minute average fill and the 1-day midpoint, in the direction of the move (hindsight, before fees):",
        [round(100 * e, 1) for _, e in sorted(edge, key=lambda x: -x[0]["usd10"])][:25])
    say("dollars a share-weighted reader could have followed: sum of usd10 x that gap / price:", round(sum(r["usd10"] * e / max(r["vwap10"], .01) for r, e in edge if e > 0)))
    for r, e in sorted(edge, key=lambda x: -x[0]["usd10"])[:15]:
        say(f"  {dt.datetime.fromtimestamp(r['t0'], dt.timezone.utc):%m-%d %H:%M} {r['market'][:55]} before {r['pre']:.3f} 5m {r['p5']} 1h {r['p60']} 1d {r['p1d']:.3f} | first 10 min ${r['usd10']:.0f} "
            f"in {r['fills10']} fills by {r['wallets10']} wallets at {r['vwap10']:.3f} | note: {r['note'][:110]!r}")
    early = [r for r in priced if r["early"] > 600]
    say("notes created over 10 minutes before they were posted:", len(early), "sampled markets priced 2c-98c")
    open(f"{OUT}/report.txt", "w").write("\n".join(lines) + "\n")

elif MODE == "seconds":
    rows = [r for r in json.load(open(f"{OUT}/sample.json")) if r["pre"] is not None and 0.02 < r["pre"] < 0.98 and r["p1d"] is not None
            and abs(r["p1d"] - r["pre"]) > .05 and r["tape_reached"] and r["usd10"] > 0]
    cond = {m["slug"]: m["conditionId"] for i in range(0, len(rows), 20) for closed in ("false", "true")
            for m in get(G + "/markets", [("slug", r["market"]) for r in rows[i:i + 20]] + [("limit", 100), ("closed", closed)]) or []}
    edges = (-600, -60, 0, 5, 15, 30, 60, 120, 300, 600); bins = collections.defaultdict(lambda: [0.0, 0.0, 0.0, set()])   # dollars, shares, shares x gap, markets
    def one(r):
        out, cursor = [], None
        for _ in range(PAGES):
            j = get(DATA + "/trades", {"condition": cond.get(r["market"]), "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})}) or {}
            d = j.get("data") or []; out += [x for x in d if r["t0"] - 600 <= x["timestamp"] < r["t0"] + 600]; cursor = (j.get("pagination") or {}).get("next_cursor")
            if not d or d[-1]["timestamp"] < r["t0"] - 600 or not cursor: break
        return r, out
    with ThreadPoolExecutor(8) as ex: got = list(ex.map(one, rows))
    for r, fills in got:
        up = r["p1d"] > r["pre"]
        for x in fills:
            yes = x["price"] if x.get("outcome_index") == 0 else 1 - x["price"]; d = x["timestamp"] - r["t0"]
            k = max(e for e in edges if e <= d); b = bins[k]
            with_move = (x["side"] == "BUY") == ((x.get("outcome_index") == 0) == up)        # the taker bought the side that won the day
            gap = (r["p1d"] - yes) * (1 if up else -1)
            b[0] += x["size"] * x["price"]; b[3].add(r["market"])
            if with_move: b[1] += x["size"]; b[2] += x["size"] * gap
    lines = [f"markets {len(rows)} (moved over 5c in a day, priced 2c-98c before, traded in the first 10 minutes); clearBook true on {sum(r['clearBook'] for r in rows)}"]
    for i, e in enumerate(edges[:-1]):
        b = bins[e]; hi = edges[i + 1]
        lines.append(f"seconds {e:>5} to {hi:>4}: ${b[0]:>9.0f} taker dollars in {len(b[3]):>3} markets | takers on the winning side bought {b[1]:>9.0f} shares, "
                     f"average {100 * b[2] / b[1] if b[1] else 0:5.1f}c a share below the 1-day midpoint (before fees), ${b[2]:>8.0f} in all")
    print("\n".join(lines)); open(f"{OUT}/seconds.txt", "w").write("\n".join(lines) + "\n")
