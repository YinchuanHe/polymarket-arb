"""Screen (idea 62): weekend box-office bins. When did the bin that won get priced, against the public numbers of the weekend?
Usage: box_office.py OUTDIR [SINCE=2026-01-01]

Reads (read requests only): Gamma /events?series_slug=box-office-openings (opening and later weekends; bins settle on the
final weekend figure on The Numbers, out on the Monday), and the taker fills of every settled event from the Data API
(/v2/trades, takerOnly), cached in OUTDIR/tape/<event>.json as [time, market index, price in YES terms, shares, taker bought YES].
Wallets are not read into any file.

Stretches, New York time, around the Sunday the weekend ends on (public numbers are not fetched; the times are the usual ones):
  before Thu 19:00 | Thu 19:00 to Fri 10:00 (preview night; preview numbers out Friday morning) | Fri 10:00 to Sat 10:00 (Friday
  estimate out Saturday morning) | Sat 10:00 to Sun 11:00 (studio weekend estimate out Sunday morning) | Sun 11:00 to Mon 12:00 |
  Mon 12:00 to the close (final figures).
Prints: the winning bin's last fill price at the end of each stretch and the dollars of its YES that traded under 0.90 and 0.95
after the fee; in which stretch its price passed 0.5 and 0.9 (first fill at or above, and the last fill below); the favourite
(highest last fill) at each boundary, how often it won, and what takers who bought it from then on (and in the first three
hours only) paid and got; the New York day and 3-hour block of the winner's last fill below 0.5 and 0.9; films a month.
Holiday weekends that end on a Monday (4-day) are left out of the stretch tables. Writes OUTDIR/box_office.json."""
import sys, os, re, json, time, statistics, collections, datetime as dt, zoneinfo, requests
OUT = sys.argv[1]; SINCE = sys.argv[2] if len(sys.argv) > 2 else "2026-01-01"
G = "https://gamma-api.polymarket.com"; D = "https://data-api.polymarket.com/v2/trades"; NY = zoneinfo.ZoneInfo("America/New_York")
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"; os.makedirs(OUT + "/tape", exist_ok=True)

def get(url, **params):
    for a in range(5):
        try:
            r = s.get(url, params=params, timeout=60)
            if r.status_code == 200: return r.json()
        except requests.RequestException: pass
        time.sleep(1 + 2 * a)
    return None

def tape(e):
    path = f"{OUT}/tape/{e['slug']}.json"
    if os.path.exists(path): return json.load(open(path))
    idx = {m["conditionId"]: i for i, m in enumerate(e["markets"])}; rows = []; conds = list(idx)
    for i in range(0, len(conds), 20):
        cursor = None
        while True:
            j = get(D, condition=",".join(conds[i:i + 20]), limit=500, takerOnly="true", **({"cursor": cursor} if cursor else {})) or {}
            for x in j.get("data") or []:
                yes = x["outcome_index"] == 0
                rows.append([x["timestamp"], idx[x["condition_id"]], round(x["price"] if yes else 1 - x["price"], 4), x["size"], (x["side"] == "BUY") == yes])
            cursor = (j.get("pagination") or {}).get("next_cursor")
            if not j.get("data") or not cursor: break
    rows.sort(); json.dump(rows, open(path, "w")); return rows

events, off = [], 0
while True:
    page = get(G + "/events", series_slug="box-office-openings", closed="true", limit=100, offset=off) or []
    events += [e for e in page if (e.get("endDate") or "") >= SINCE]; off += len(page)
    if len(page) < 100: break
print(f"settled events since {SINCE}: {len(events)}", flush=True)

NAMES = ["before Thu 19:00", "Thu 19:00-Fri 10:00", "Fri 10:00-Sat 10:00", "Sat 10:00-Sun 11:00", "Sun 11:00-Mon 12:00", "Mon 12:00-close"]
rows = []
for n, e in enumerate(sorted(events, key=lambda e: e["endDate"])):
    win = [i for i, m in enumerate(e["markets"]) if json.loads(m.get("outcomePrices") or '["0","0"]')[0] == "1"]
    closed = max((m.get("closedTime") or "") for m in e["markets"])[:19].replace(" ", "T")
    if len(win) != 1 or len(e["markets"]) < 3 or not closed: continue
    w = win[0]; end = dt.datetime.fromisoformat(closed + "+00:00").timestamp()
    sun = dt.datetime.fromisoformat(e["endDate"].replace("Z", "+00:00")).date(); sun -= dt.timedelta(days=(sun.weekday() + 1) % 7)
    at = lambda back, hour: dt.datetime.combine(sun - dt.timedelta(days=back), dt.time(hour), NY).timestamp()
    edges = [0, at(3, 19), at(2, 10), at(1, 10), at(0, 11), at(-1, 12), end]
    rate = [((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0 for m in e["markets"]]
    fee = lambda i, p: rate[i] * p * (1 - p)
    fills = [x for x in tape(e) if x[0] < end]
    kind = "4-day" if "4-day" in e["slug"] else "opening" if "opening" in e["slug"] else "later weekend"
    row = {"slug": e["slug"], "kind": kind, "film": re.split(r"-(?:\d-day-)?opening-weekend|-\d(?:st|nd|rd|th)-weekend", e["slug"])[0], "sunday": str(sun),
           "volume": float(e.get("volume") or 0), "fee": rate[w], "fills": len(fills), "last": [None] * 6, "u90": [0.0] * 6, "u95": [0.0] * 6,
           "g95": [0.0] * 6, "sell95": [0.0] * 6, "usd": [0.0] * 6, "fav": {}}
    stretch = lambda t: max(i for i in range(6) if t >= edges[i])
    wf = [x for x in fills if x[1] == w]
    for x in fills: row["usd"][stretch(x[0])] += x[3] * (x[2] if x[4] else 1 - x[2])
    for x in wf:
        k = stretch(x[0]); row["last"][k] = x[2]; cost = x[2] + fee(w, x[2])
        if x[4] and cost < 0.90: row["u90"][k] += x[3] * x[2]
        if x[4] and cost < 0.95: row["u95"][k] += x[3] * x[2]; row["g95"][k] += x[3] * (1 - cost)
        if not x[4] and x[2] < 0.95: row["sell95"][k] += x[3] * x[2]
    for lvl in (0.5, 0.9):
        first = next((x[0] for x in wf if x[2] >= lvl), None); below = [x[0] for x in wf if x[2] < lvl]
        row[f"first{lvl}"] = stretch(first) if first else None; row[f"good{lvl}"] = stretch(below[-1]) if below else 0
        row[f"when{lvl}"] = f"{dt.datetime.fromtimestamp(below[-1], NY):%a} {dt.datetime.fromtimestamp(below[-1], NY).hour // 3 * 3:02d}h" if below and below[-1] > edges[1] else None
    for k in range(1, 6):                                    # the favourite at the start of stretch k
        last = {}
        for x in fills:
            if x[0] < edges[k]: last[x[1]] = x[2]
        if not last: continue
        fav = max(last, key=last.get); after = [x for x in fills if x[0] >= edges[k] and x[1] == fav and x[4]]
        row["fav"][k] = {"p": last[fav], "won": fav == w, "paid": sum(x[3] * (x[2] + fee(fav, x[2])) for x in after), "got": sum(x[3] for x in after) if fav == w else 0.0,
                         "paid3": sum(x[3] * (x[2] + fee(fav, x[2])) for x in after if x[0] < edges[k] + 10800), "got3": sum(x[3] for x in after if x[0] < edges[k] + 10800) if fav == w else 0.0}
    rows.append(row)
    if n % 40 == 0: print(n, e["slug"], len(fills), flush=True)
json.dump(rows, open(OUT + "/box_office.json", "w"))

months = collections.defaultdict(set)
for r in rows:
    if r["kind"] != "later weekend": months[r["sunday"][:7]].add(r["film"])
print(f"\nevents with one winning bin {len(rows)}: " + ", ".join(f"{k} {v}" for k, v in collections.Counter(r['kind'] for r in rows).items()) + f"; with fees {sum(1 for r in rows if r['fee'])}")
print("films opening a month (distinct films with an opening-weekend event): " + ", ".join(f"{m} {len(f)}" for m, f in sorted(months.items())))
vol = sorted(r["volume"] for r in rows)
print(f"dollars an event: median ${statistics.median(vol):,.0f}, total ${sum(vol):,.0f}, largest event {vol[-1] / sum(vol):.0%}, largest five {sum(vol[-5:]) / sum(vol):.0%}")

def report(rs, label):
    wk = len({r["sunday"] for r in rs})
    print(f"\n{label}: {len(rs)} events over {wk} weekends, ${sum(r['volume'] for r in rs) / wk:,.0f} a weekend")
    print("  stretch               all taker $/wkd  winner's last fill: events, median, share >=0.9   winner bought <0.90: $/wkd   <0.95: $/wkd (hindsight gain $/wkd, largest event)   sold <0.95 $/wkd   passes 0.5 first/for good   passes 0.9 first/for good")
    for k, name in enumerate(NAMES):
        last = [r["last"][k] for r in rs if r["last"][k] is not None]; g = sum(r["g95"][k] for r in rs)
        print(f"  {name:20s} ${sum(r['usd'][k] for r in rs) / wk:10,.0f}       {len(last):4d}, {statistics.median(last) if last else float('nan'):.3f}, {sum(1 for p in last if p >= 0.9) / max(len(last), 1):.2f}"
              f"                    ${sum(r['u90'][k] for r in rs) / wk:8,.0f}        ${sum(r['u95'][k] for r in rs) / wk:8,.0f} (${g / wk:7,.0f}, {max(r['g95'][k] for r in rs) / g if g else 0:.0%})"
              f"              ${sum(r['sell95'][k] for r in rs) / wk:8,.0f}        {sum(1 for r in rs if r['first0.5'] == k):3d} / {sum(1 for r in rs if r['good0.5'] == k):3d}              {sum(1 for r in rs if r['first0.9'] == k):3d} / {sum(1 for r in rs if r['good0.9'] == k):3d}")
    for lvl in (0.5, 0.9):
        print(f"  last fill of the winner below {lvl}, after Thu 19:00, by New York day and 3-hour block: " + ", ".join(f"{k} {v}" for k, v in collections.Counter(r[f"when{lvl}"] for r in rs if r[f"when{lvl}"]).most_common(9)))
    print("  favourite at the start of the stretch: events, mean price, won; takers buying it from then: paid, got, result, largest event's share of |result|")
    for k in range(1, 6):
        c = [r["fav"][str(k)] if str(k) in r["fav"] else r["fav"].get(k) for r in rs]; c = [x for x in c if x]
        if not c: continue
        paid = sum(x["paid"] for x in c); got = sum(x["got"] for x in c); each = [abs(x["got"] - x["paid"]) for x in c]
        print(f"  {NAMES[k]:20s} {len(c):4d}, {statistics.mean(x['p'] for x in c):.3f}, {sum(x['won'] for x in c) / len(c):.3f}; ${paid:,.0f}, ${got:,.0f}, ${got - paid:+,.0f} ({(got - paid) / paid if paid else 0:+.1%}), {max(each) / sum(each) if sum(each) else 0:.0%}")
        p3 = sum(x["paid3"] for x in c); g3 = sum(x["got3"] - x["paid3"] for x in c); e3 = [abs(x["got3"] - x["paid3"]) for x in c]
        print(f"      bought in the first 3 hours only: {sum(1 for x in c if x['paid3'] > 0)} events, paid ${p3:,.0f}, result ${g3:+,.0f} ({g3 / p3 if p3 else 0:+.1%}), largest event {max(e3) / sum(e3) if sum(e3) else 0:.0%}; "
              f"at 0.50-0.90: paid ${sum(x['paid3'] for x in c if 0.5 <= x['p'] < 0.9):,.0f}, result ${sum(x['got3'] - x['paid3'] for x in c if 0.5 <= x['p'] < 0.9):+,.0f}")
        for lo, hi in ((0, 0.5), (0.5, 0.8), (0.8, 0.9), (0.9, 0.96), (0.96, 1.01)):
            b = [x for x in c if lo <= x["p"] < hi]
            if b: print(f"      favourite at {lo:.2f}-{hi:.2f}: {len(b):3d} events, mean price {statistics.mean(x['p'] for x in b):.3f}, won {sum(x['won'] for x in b) / len(b):.3f}; paid ${sum(x['paid'] for x in b):,.0f}, result ${sum(x['got'] - x['paid'] for x in b):+,.0f}")

std = [r for r in rows if r["kind"] != "4-day"]
report([r for r in std if r["kind"] == "opening"], "OPENING WEEKENDS")
report([r for r in std if r["kind"] == "later weekend"], "LATER WEEKENDS")
late = sorted({r["sunday"] for r in std})[-8:]
report([r for r in std if r["sunday"] in late], "THE LAST 8 WEEKENDS, BOTH KINDS")
