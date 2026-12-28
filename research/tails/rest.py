"""Trials 48 and 49 (PLAN_REST.txt): the cheap side of a ladder in its last days, bought with a resting bid.
Usage: rest.py OUTDIR SETTLED.jsonl [SETTLED.jsonl ...] [--groups numeric,crypto,deadline,rest]
       (SETTLED files are research/screens/settled_census.py's; public Data API only; full tapes are cached in OUTDIR/full)

Window: 72 to 24 hours before the scheduled end; markets listed at least four days before it.
Signal: the first taker buy of a side in the window at p0, 0.85 <= p0 < 0.99. The other side is the cheap side.
Order:  a bid for the cheap side at b = 1 - p0 for $25, from 60 seconds after the signal to the end of the window.
Fill:   through  later prints that price the cheap side strictly under b (a taker buy of the favourite above p0, or a
                 taker sell of the cheap side under b), share for share up to the $25;
        touch    the same with prints at b counted too (front of the queue; printed for comparison).
Gain a share: 1 - b if the cheap side wins, -b if not; no fee. One bid a market.
Prints for each group, band and fill rule: signals, filled bids, events, mean b, cents a share with a standard error
clustered by event, t, the halves by end date, bids won, filled bids a month, dollars staked and made at the $25 cap,
the t of the dollars a market, and the most dollars resting or held at one time."""
import sys, json, gzip, os, re, time, math, collections, statistics, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import requests

args = sys.argv[1:]; WANT = ("numeric", "crypto", "deadline", "the rest")
if "--groups" in args: i = args.index("--groups"); WANT = tuple(g.replace("rest", "the rest") if g == "rest" else g for g in args[i + 1].split(",")); del args[i:i + 2]
OUT, FILES = args[0], args[1:]
D = "https://data-api.polymarket.com/v2"; HEAD = {"User-Agent": "research-screen/0.1"}
os.makedirs(OUT + "/full", exist_ok=True); FROM, TO, PAGES, LAG, STAKE = 72 * 3600, 24 * 3600, 30, 60, 25.0
FAMILIES = [("mentions", ("Mentions",)), ("tweet counts", ("Tweet Markets",)), ("weather", ("Weather", "Temperature", "Daily Temperature")),
            ("games", ("Sports", "Esports", "Games")), ("crypto", ("Crypto", "Crypto Prices", "Bitcoin")),
            ("shares and indices", ("Stocks", "Equities", "Indices", "Earnings", "Finance")),
            ("economy", ("Economy", "Fed", "Fed Rates", "Economic Policy", "Business")), ("elections", ("Elections", "Global Elections", "US Election")),
            ("geopolitics", ("Geopolitics", "Middle East", "Ukraine", "World")), ("politics", ("Politics",)),
            ("tech and AI", ("Tech", "AI", "Science")), ("culture", ("Culture", "Pop Culture", "Movies", "Music", "Awards"))]
NUMERIC = ("tweet counts", "shares and indices", "economy", "weather")
DEADLINE = r"-by-|-before-20\d\d|-before-(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|-in-20\d\d$"
BANDS = [(0.85, 0.99), (0.85, 0.95), (0.95, 0.99)]     # the first is the trials' band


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
    if r["fam"] in NUMERIC: return "numeric"
    if r["fam"] == "crypto": return "crypto"
    if r["fam"] == "games": return "games"
    if re.search(DEADLINE, r["slug"]) and r["fam"] != "weather": return "deadline"
    return "the rest"


def get(url, params):
    for a in range(5):
        try:
            r = requests.get(url, params=params, timeout=40, headers=HEAD)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + a)
    return None


def tape(r):
    """Every taker print inside the window as [ts, price, size, outcome index, 1 for a buy and 0 for a sell], or None when PAGES pages do not reach it."""
    path = f"{OUT}/full/{r['cond']}.json.gz"
    if os.path.exists(path): return json.load(gzip.open(path, "rt"))
    lo, hi = r["te"] - FROM, r["te"] - TO; fills, cursor, reached = [], None, False
    for _ in range(PAGES):
        j = get(D + "/trades", {"condition": r["cond"], "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})})
        if j is None: return None                      # the request failed five times: nothing is cached, the market is left out
        d = j.get("data") or []
        fills += [[x["timestamp"], x["price"], x["size"], x.get("outcome_index"), 1 if x["side"] == "BUY" else 0] for x in d if lo <= x["timestamp"] <= hi]
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not d or not cursor or d[-1]["timestamp"] < lo: reached = True; break
    out = fills if reached else None
    with gzip.open(path + ".part", "wt") as f: json.dump(out, f)
    os.replace(path + ".part", path)
    return out


rows = {}
for f in FILES:
    for l in open(f):
        try: r = json.loads(l); r["t0"], r["t1"], r["te"] = ts(r["start"]), ts(r["closed"]), ts(r["end"])
        except Exception: continue
        if r["te"] - r["t0"] >= 4 * 86400 and r["t1"] >= r["te"] - FROM:
            r["fam"] = family(r["tags"]); r["grp"] = group(r)
            if r["grp"] in WANT: rows[r["cond"]] = r
rows = list(rows.values())
print(f"markets listed four days or more before their end date and open 72 hours before it, in {', '.join(WANT)}: {len(rows)}", flush=True)
tapes = []
with ThreadPoolExecutor(32) as ex:
    for n, t in enumerate(ex.map(tape, rows)):
        tapes.append(t)
        if n % 2000 == 1999: print("tapes", n + 1, flush=True)

bids = []; missed = 0
for r, prints in zip(rows, tapes):
    if prints is None: missed += 1; continue
    prints = sorted((x for x in prints if x[3] in (0, 1) and x[0] <= r["t1"]), key=lambda x: x[0])
    sig = next((x for x in prints if x[4] == 1 and BANDS[0][0] <= x[1] < BANDS[0][1]), None)
    if not sig: continue
    fav, p0 = sig[3], sig[1]; b = round(1 - p0, 4); cap = STAKE / b; won = (r["yes"] == 1.0) == (fav == 1)   # the cheap side wins when the favourite does not
    got = {"through": 0.0, "touch": 0.0}; first = {}
    for t, price, size, idx, buy in prints:
        if t < sig[0] + LAG: continue
        if buy and idx == fav: c = 1 - price          # a taker buys the favourite: the cheap side is priced at 1 - price
        elif not buy and idx != fav: c = price        # a taker sells the cheap side
        else: continue
        for rule, ok in (("through", c < b - 1e-9), ("touch", c <= b + 1e-9)):
            if ok and got[rule] < cap: got[rule] = min(cap, got[rule] + size); first.setdefault(rule, t)
    bids.append({"grp": r["grp"], "fam": r["fam"], "event": r["event"], "cond": r["cond"], "slug": r["slug"], "end": r["te"], "sig": sig[0], "p0": p0, "b": b,
                 "gain": (1.0 if won else 0.0) - b, "won": won, "through": got["through"], "touch": got["touch"], "t_through": first.get("through"), "t_touch": first.get("touch")})
json.dump(bids, open(OUT + "/bids.json", "w"))


def line(sel, value, weight=lambda x: 1.0):
    """Mean of value with weights, standard error clustered by event."""
    by = collections.defaultdict(lambda: [0.0, 0.0])
    for x in sel: v = by[x["event"]]; v[0] += value(x); v[1] += weight(x)
    k = len(by); w = sum(v[1] for v in by.values())
    if k < 5 or not w: return None
    m = sum(v[0] for v in by.values()) / w
    se = math.sqrt(k / (k - 1) * sum((v[0] - m * v[1]) ** 2 for v in by.values())) / w
    return m, se, (m / se if se else 0.0)


def peak(sel, rule):
    """The most dollars resting or held at one time: a bid holds $25 from 60 seconds after its signal to the end of the window, and what it filled until the end date."""
    ev = []
    for x in sel:
        ev += [(x["sig"] + LAG, STAKE), (x["end"] - TO, -(STAKE - x[rule] * x["b"])), (x["end"], -x[rule] * x["b"])]
    top = cur = 0.0
    for _, d in sorted(ev): cur += d; top = max(top, cur)
    return top


out = []
if bids:
    ends = [x["end"] for x in bids]; months = max((max(ends) - min(ends)) / (30.44 * 86400), 1)
    out += [f"{len(rows)} markets read, {missed} left out (window not reached in {PAGES} pages); {len(bids)} signals; end dates "
            f"{dt.datetime.fromtimestamp(min(ends), dt.timezone.utc):%Y-%m-%d} to {dt.datetime.fromtimestamp(max(ends), dt.timezone.utc):%Y-%m-%d}.", "",
            f"{'group':9} {'p0':9} {'fill':8} {'sigs':>5} {'bids':>5} {'evts':>5} {'b':>6} {'c/share':>8} {'se':>5} {'t':>6} {'half1':>7} {'half2':>7} {'won':>5} {'bids/mo':>8} "
            f"{'staked $':>9} {'made $':>8} {'t of $':>6} {'peak $':>8}"]
    for g in WANT:
        for lo, hi in BANDS:
            sigs = [x for x in bids if x["grp"] == g and lo <= x["p0"] < hi]
            for rule in ("through", "touch"):
                sel = [x for x in sigs if x[rule] > 0]; x = line(sel, lambda v: v["gain"])
                if not x: continue
                order = sorted(sel, key=lambda v: v["end"]); h = len(order) // 2
                hm = [100 * statistics.mean(v["gain"] for v in part) for part in (order[:h], order[h:])]
                usd = line(sel, lambda v: v[rule] * v["gain"])
                out.append(f"{g:9} {lo:.2f}-{hi:.2f} {rule:8} {len(sigs):5d} {len(sel):5d} {len({v['event'] for v in sel}):5d} {statistics.mean(v['b'] for v in sel):6.3f} "
                           f"{100 * x[0]:+8.2f} {100 * x[1]:5.2f} {x[2]:+6.2f} {hm[0]:+7.2f} {hm[1]:+7.2f} {sum(v['won'] for v in sel):5d} {len(sel) / months:8.1f} "
                           f"{sum(v[rule] * v['b'] for v in sel):9,.0f} {sum(v[rule] * v['gain'] for v in sel):+8,.0f} {usd[2]:+6.2f} {peak(sigs, rule):8,.0f}")
        out.append("")
    for g in WANT:
        sel = [x for x in bids if x["grp"] == g and x["through"] > 0]
        if len({x["event"] for x in sel}) < 6: continue
        fam = collections.defaultdict(list)
        for v in sel: fam[v["fam"]].append(v)
        out.append(f"{g}, 0.85-0.99, through, by family: " + "; ".join(
            f"{k} {len(v)} bids {100 * statistics.mean(z['gain'] for z in v):+.2f}c ${sum(z['through'] * z['gain'] for z in v):+,.0f}" for k, v in sorted(fam.items(), key=lambda kv: -len(kv[1]))))
        ev = collections.defaultdict(float)
        for v in sel: ev[v["event"]] += v["gain"]
        top = sorted(ev.items(), key=lambda kv: -abs(kv[1]))[:5]
        out.append(f"{g}: largest events by gain in shares: " + "; ".join(f"{k[:40]} {v:+.2f}" for k, v in top))
        x = line([v for v in sel if v["event"] != top[0][0]], lambda v: v["gain"])
        if x: out.append(f"{g}: without the largest event {100 * x[0]:+.2f}c a share (se {100 * x[1]:.2f}, t {x[2]:+.2f})")
        size = sorted(v["through"] * v["b"] for v in sel)
        out.append(f"{g}: dollars filled a bid: median {statistics.median(size):.2f}, at the $25 cap {sum(s > 24.99 for s in size)} of {len(size)}; "
                   f"by price of the bid: " + "; ".join(f"{lo:.2f}-{hi:.2f} {len(z)} bids {100 * statistics.mean(q['gain'] for q in z):+.2f}c"
                                                        for lo, hi in ((0.01, 0.03), (0.03, 0.06), (0.06, 0.10), (0.10, 0.1501)) for z in [[q for q in sel if lo < q['b'] <= hi]] if z))
        out.append("")
open(OUT + "/result.txt", "w").write("\n".join(out) + "\n")
print("\n".join(out))
