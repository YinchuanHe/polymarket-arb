"""Screens (round 8, ideas 92, 93, 94): every taker print of settled markets from 72 hours before the scheduled end to the close.
Usage: last_days.py OUTDIR SETTLED.jsonl [SETTLED.jsonl ...]   (settled_census.py's rows; Data API /v2/trades, read requests only)

The tape of a market is paged from its newest print back to 72 hours before the end and cached in OUTDIR/all as
[ts, price, size, outcome index, 1 for a taker buy and 0 for a taker sell]. A market whose tape needs more than PAGES pages
is left out and counted (these are the busiest markets). Everything is held to settlement; a taker pays the fee, a maker none.
Two means where it matters: by dollars, and by market (each market's cents a share, averaged). Standard errors by event.

  92 CARRY   taker buys at 0.99 or more, before and after the scheduled end: what a dollar makes, how often the side loses,
             and how many days the dollar is tied up until the market closes.
  93 SOLD    the maker's side of taker SELLS in the 72 hours before the end: somebody leaves instead of waiting, and a resting
             bid buys from them. By the maker's price. Next to it, the maker's side of taker BUYS (the maker buys the other
             outcome at one minus the price), and the two together: on Polymarket's book a bid for one outcome is the same
             order as an offer of the other, so a resting bid is filled by both kinds of taker and cannot choose.
  94 FAR     a resting bid 10c under the median of the last five prints (within six hours), on either outcome, for $25:
             filled at its own price by a print at or through it, then nothing more in that market for six hours.
A screen: it points, it is not a result."""
import sys, json, gzip, os, re, math, collections, statistics, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import requests

OUT, FILES = sys.argv[1], sys.argv[2:]; D = "https://data-api.polymarket.com/v2"; FROM = 72 * 3600; PAGES = 40
os.makedirs(OUT + "/all", exist_ok=True); s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
FAMILIES = [("mentions", ("Mentions",)), ("tweet counts", ("Tweet Markets",)), ("weather", ("Weather", "Temperature", "Daily Temperature")),   # tape_cuts.py's map
            ("games", ("Sports", "Esports", "Games")), ("crypto", ("Crypto", "Crypto Prices", "Bitcoin")),
            ("shares and indices", ("Stocks", "Equities", "Indices", "Earnings", "Finance")),
            ("economy", ("Economy", "Fed", "Fed Rates", "Economic Policy", "Business"))]
NUMERIC = ("tweet counts", "shares and indices", "economy", "weather")
DEADLINE = r"-by-|-before-20\d\d|-before-(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|-in-20\d\d$"


def ts(x):
    x = x.strip().replace(" ", "T").replace("Z", "+00:00")
    if x.endswith("+00"): x += ":00"
    if "+" not in x[10:]: x += "+00:00"
    return dt.datetime.fromisoformat(x[:-6].split(".")[0] + x[-6:]).timestamp()


def family(tags):
    for name, labels in FAMILIES:
        if any(t in labels for t in tags): return name
    return "other"


def group(r):
    if r["fam"] == "games": return "games"
    if r["fam"] in NUMERIC: return "numeric"
    if r["fam"] == "crypto": return "crypto"
    if re.search(DEADLINE, r["slug"]): return "deadline"
    return "the rest"


def get(url, params):
    import time
    for a in range(5):
        try:
            r = s.get(url, params=params, timeout=60)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None


def tape(r):
    path = f"{OUT}/all/{r['cond']}.json.gz"
    if os.path.exists(path): return json.load(gzip.open(path, "rt"))
    lo, fills, cursor, reached = r["te"] - FROM, [], None, False
    for _ in range(PAGES):
        j = get(D + "/trades", {"condition": r["cond"], "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})})
        if j is None: return None
        d = j.get("data") or []
        fills += [[x["timestamp"], x["price"], x["size"], x.get("outcome_index"), 1 if x["side"] == "BUY" else 0] for x in d if x["timestamp"] >= lo]
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not d or not cursor or d[-1]["timestamp"] < lo: reached = True; break
    out = fills if reached else None
    with gzip.open(path + ".part", "wt") as f: json.dump(out, f)
    os.replace(path + ".part", path)
    return out


def line(label, recs):
    """recs: (event, market, shares, dollars, gain). Prints by dollars and by market with event-clustered errors."""
    if not recs: print(f"  {label:34} nothing"); return
    ev = collections.defaultdict(lambda: [0.0, 0.0]); mk = collections.defaultdict(lambda: [0.0, 0.0, None])
    for e, m, n, usd, g in recs:
        ev[e][0] += usd; ev[e][1] += g; mk[m][0] += n; mk[m][1] += g; mk[m][2] = e
    usd = sum(v[0] for v in ev.values()); gain = sum(v[1] for v in ev.values()); k = len(ev); r = gain / usd
    se = math.sqrt(k / (k - 1) * sum((v[1] - r * v[0]) ** 2 for v in ev.values())) / usd if k > 1 else float("nan")
    per = {m: v[1] / v[0] for m, v in mk.items() if v[0] > 0}; mm = statistics.mean(per.values()); be = collections.defaultdict(list)
    for m, c in per.items(): be[mk[m][2]].append(c)
    se2 = math.sqrt(k / (k - 1) * sum((sum(v) - mm * len(v)) ** 2 for v in be.values())) / len(per) if k > 1 else float("nan")
    print(f"  {label:34} {len(per):6} mkts {k:5} events  ${usd:12,.0f}  made ${gain:+11,.0f}  {100 * r:+6.2f}% of dollars (t {r / se if se else 0:+5.2f})   "
          f"by market {100 * mm:+6.2f}c a share (t {mm / se2 if se2 else 0:+5.2f})")


if __name__ == "__main__":
    rows = {}
    for f in FILES:
        for l in open(f):
            try: r = json.loads(l); r["t0"], r["t1"], r["te"] = ts(r["start"]), ts(r["closed"]), ts(r["end"])
            except Exception: continue
            r["fam"] = family(r["tags"]); r["grp"] = group(r); rows[r["cond"]] = r
    rows = list(rows.values()); print(f"settled markets: {len(rows)}", flush=True); tapes = []
    with ThreadPoolExecutor(32) as ex:
        for n, t in enumerate(ex.map(tape, rows)):
            tapes.append(t)
            if n % 4000 == 3999: print("tapes", n + 1, flush=True)
    kept = [(r, sorted((x for x in t if x[3] in (0, 1)), key=lambda x: x[0])) for r, t in zip(rows, tapes) if t is not None]
    print(f"tapes read: {len(kept)}; left out (over {PAGES} pages or a failed request): {len(rows) - len(kept)}; prints: {sum(len(t) for _, t in kept):,}")
    won = lambda r, idx: 1.0 if (r["yes"] == 1.0) == (idx == 0) else 0.0

    print("\n92 CARRY: taker buys at 0.99 or more (fee in)")
    cells = collections.defaultdict(list); days = collections.defaultdict(lambda: [0.0, 0.0]); lost = collections.defaultdict(set)
    for r, t in kept:
        rate = r["fee"] or 0
        for when, p, n, idx, buy in t:
            if not buy or not 0.99 <= p < 1: continue
            band = "0.990-0.995" if p < 0.995 else "0.995-0.999" if p < 0.999 else "0.999"
            for key in ((("before the end" if when <= r["te"] else "after the end"), band), ("all", band), ("all", "all"), (r["grp"], "all")):
                w = won(r, idx); cells[key].append((r["event"], r["cond"], n, n * p, n * (w - p - rate * p * (1 - p))))
                days[key][0] += n * p; days[key][1] += n * p * max(0.0, r["t1"] - when) / 86400
                if not w: lost[key].add(r["cond"])
    for key in sorted(cells):
        line(f"{key[0]}, {key[1]}", cells[key]); d = days[key]
        print(f"  {'':34} the side lost in {len(lost[key])} markets; a dollar waits {d[1] / d[0]:.2f} days for the close")

    print("\n93 SOLD: the maker's side, 72 hours before the end to the end (no fee)")
    BANDS = [("0.01-0.05", .01, .05), ("0.05-0.15", .05, .15), ("0.15-0.50", .15, .50), ("0.50-0.85", .50, .85), ("0.85-0.95", .85, .95), ("0.95-0.99", .95, .99), ("0.99-1", .99, 1)]
    cells = collections.defaultdict(list)
    for r, t in kept:
        for when, p, n, idx, buy in t:
            if when > r["te"]: continue
            mp, midx = (1 - p, 1 - idx) if buy else (p, idx)        # what the maker bought, and at what price
            b = next((name for name, lo, hi in BANDS if lo <= mp < hi), None)
            if b is None: continue
            rec = (r["event"], r["cond"], n, n * mp, n * (won(r, midx) - mp))
            kind = "a taker bought the other side" if buy else "a taker sold to the bid"
            for g in ("all", r["grp"]): cells[(g, kind, b)].append(rec); cells[(g, "either (the same resting bid)", b)].append(rec)
    for g in ("all", "numeric", "crypto", "deadline", "the rest", "games"):
        print(f" {g}")
        for kind in ("a taker sold to the bid", "a taker bought the other side", "either (the same resting bid)"):
            for b, _, _ in BANDS: line(f"{kind.split(' (')[0][9:] if kind[0] == 'a' else 'either'} {b}"[:34], cells[(g, kind, b)])

    print("\n94 FAR: a bid 10c under the median of the last five prints, $25, one fill a market in six hours (no fee)")
    cells = collections.defaultdict(list); back = collections.defaultdict(list)
    for r, t in kept:
        q = [(when, p if idx == 0 else 1 - p, n) for when, p, n, idx, buy in t if when <= r["te"]]; quiet = [0, 0]
        for i in range(5, len(q)):
            when, price, n = q[i]; prev = [x for x in q[i - 5:i] if x[0] >= when - 6 * 3600]
            if len(prev) < 5: continue
            ref = statistics.median(x[1] for x in prev)
            for side in (0, 1):                                    # side 0 bids for outcome 0 under ref; side 1 for outcome 1 under 1 - ref
                bid = (ref if side == 0 else 1 - ref) - 0.10; seen = price if side == 0 else 1 - price
                if bid < 0.02 or seen > bid + 1e-9 or when < quiet[side]: continue
                quiet[side] = when + 6 * 3600; shares = min(25.0 / bid, n)
                rec = (r["event"], r["cond"], shares, shares * bid, shares * (won(r, side) - bid))
                band = "bid under 0.20" if bid < 0.20 else "bid 0.20-0.50" if bid < 0.50 else "bid 0.50 or more"
                last = "last 6 hours" if when > r["te"] - 6 * 3600 else "earlier"
                for key in (("all", "all"), (r["grp"], "all"), ("all", band), ("all", last)): cells[key].append(rec)
                later = [x[1] if side == 0 else 1 - x[1] for x in q[i + 1:] if when + 300 <= x[0]][:5]
                if len(later) == 5: back[("all", "all")].append(statistics.median(later) - bid); back[(r["grp"], "all")].append(statistics.median(later) - bid)
    for key in sorted(cells):
        line(f"{key[0]}, {key[1]}", cells[key])
        if key in back: print(f"  {'':34} the next five prints, five minutes on or later, are {100 * statistics.mean(back[key]):+.2f}c from the bid at the mean, {100 * statistics.median(back[key]):+.2f}c at the median ({len(back[key])} fills)")
