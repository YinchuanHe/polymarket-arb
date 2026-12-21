"""Screen (idea 61): the weekly Netflix number-one markets. What did the title that won cost during the week, and was the favourite right?
Usage: netflix_weekly.py OUTDIR [SINCE=2025-12-01]

Reads (read requests only): Gamma /events for the eight weekly series (top and #2, movie and show, US and global), and the
taker fills of every settled event from the Data API (/v2/trades, takerOnly), cached in OUTDIR/tape/<event>.json as
[time, market index, price in YES terms, shares, taker bought YES]. Wallets are not read into any file.

The list is published on a Tuesday at 15:00 New York time and covers Monday to Sunday. Checkpoints are noon New York time on the
Thursday, Saturday, Monday (the week is over, nothing published) and Tuesday (three hours before) ahead of it. At a checkpoint
the price of a title is its last taker fill before it; the favourite is the title with the highest such price.
Prints, by checkpoint: the winner's price, how often the favourite won against what it cost, and what takers who bought the
favourite's YES from then to publication paid and got (fee in). Then the dollars of the winner's YES that traded under 0.95
after the fee (taker buys: asks that were there; taker sells: what a resting bid would have been given), by stretch of the week.
Writes OUTDIR/netflix_weekly.json (one row an event)."""
import sys, os, json, time, statistics, datetime as dt, zoneinfo, requests
OUT = sys.argv[1]; SINCE = sys.argv[2] if len(sys.argv) > 2 else "2025-12-01"
G = "https://gamma-api.polymarket.com"; D = "https://data-api.polymarket.com/v2/trades"; NY = zoneinfo.ZoneInfo("America/New_York")
SERIES = ["top-netflix-movie-week", "top-netflix-show-week", "1-us-netflix-movie", "1-us-netflix-show",
          "2-netflix-movie", "2-netflix-show", "2-us-netflix-movie", "2-us-netflix-show"]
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
    """Taker fills of one event, oldest first (cached)."""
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

events = []
for sl in SERIES:
    off = 0
    while True:
        page = get(G + "/events", series_slug=sl, closed="true", limit=100, offset=off) or []
        events += [dict(e, series=sl) for e in page if (e.get("endDate") or "") >= SINCE]; off += len(page)
        if len(page) < 100: break
print(f"settled events since {SINCE}: {len(events)} in {len(SERIES)} series", flush=True)

CHECK = [("Thu", 5), ("Sat", 3), ("Mon", 1), ("Tue", 0)]           # days before the Tuesday of publication, at noon New York
STRETCH = ["open to Thu noon", "Thu to Sat noon", "Sat to Mon noon", "Mon to Tue noon", "Tue noon to 15:00"]
rows = []
for n, e in enumerate(sorted(events, key=lambda e: e["endDate"])):
    closed = max((m.get("closedTime") or "") for m in e["markets"])[:19].replace(" ", "T")    # end dates were written four ways over the year
    if not closed: continue
    day = dt.datetime.fromisoformat(closed + "+00:00").astimezone(NY).date()
    day -= dt.timedelta(days=(day.weekday() - 1) % 7)                 # the Tuesday at or before the markets closed
    pub = dt.datetime.combine(day, dt.time(15), NY).timestamp()
    win = [i for i, m in enumerate(e["markets"]) if json.loads(m.get("outcomePrices") or '["0","0"]')[0] == "1"]
    if len(win) != 1: continue
    w = win[0]; fills = [x for x in tape(e) if x[0] < pub]
    rate = [((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0 for m in e["markets"]]
    fee = lambda i, p: rate[i] * p * (1 - p)
    row = {"slug": e["slug"], "series": e["series"], "pub": pub, "volume": float(e.get("volume") or 0), "fills": len(fills), "fee": rate[w],
           "winner_other": "other" in (e["markets"][w].get("groupItemTitle") or e["markets"][w]["question"]).lower(), "check": {}}
    noon = {name: pub - 3 * 3600 - back * 86400 for name, back in CHECK}
    for name, t in noon.items():
        last = {}
        for x in fills:
            if x[0] < t: last[x[1]] = x[2]
        if not last: continue
        fav = max(last, key=last.get); after = [x for x in fills if x[0] >= t and x[1] == fav and x[4]]
        row["check"][name] = {"winner": last.get(w), "fav": last[fav], "fav_won": fav == w, "priced": len(last),
                              "paid": sum(x[3] * (x[2] + fee(fav, x[2])) for x in after), "got": sum(x[3] for x in after) if fav == w else 0.0}
    edges = [0] + [noon[k] for k, _ in CHECK] + [pub]
    row["cheap_buy"] = [0.0] * 5; row["cheap_sell"] = [0.0] * 5; row["cheap_gain"] = [0.0] * 5
    for x in fills:
        if x[1] != w or x[2] + fee(w, x[2]) >= 0.95: continue
        k = max(i for i in range(5) if x[0] >= edges[i])
        if x[4]: row["cheap_buy"][k] += x[3] * x[2]; row["cheap_gain"][k] += x[3] * (1 - x[2] - fee(w, x[2]))
        else: row["cheap_sell"][k] += x[3] * x[2]
    rows.append(row)
    if n % 40 == 0: print(n, e["slug"], len(fills), flush=True)
json.dump(rows, open(OUT + "/netflix_weekly.json", "w"))

weeks = len({r["pub"] for r in rows})
print(f"\nevents with one winner {len(rows)} over {weeks} weeks; with fees {sum(1 for r in rows if r['fee'])}; winner is 'Other' in {sum(r['winner_other'] for r in rows)}; "
      f"dollars an event median ${statistics.median(r['volume'] for r in rows):,.0f}, all events a week ${sum(r['volume'] for r in rows) / weeks:,.0f}")

def table(rs, label):
    print(f"\n{label}: {len(rs)} events")
    print("  noon of  events  winner had a price  winner's price median (mean)  favourite's price mean  favourite won  takers buying the favourite after: paid, got, result  largest event's share of |result|")
    for name, _ in CHECK:
        c = [r["check"][name] for r in rs if name in r["check"]]
        if not c: continue
        wp = [x["winner"] for x in c if x["winner"] is not None]; paid = sum(x["paid"] for x in c); got = sum(x["got"] for x in c)
        each = [abs(x["got"] - x["paid"]) for x in c]
        print(f"  {name:7s} {len(c):6d}  {len(wp):6d}              {statistics.median(wp):.3f} ({statistics.mean(wp):.3f})                 {statistics.mean(x['fav'] for x in c):.3f}"
              f"                  {sum(x['fav_won'] for x in c)}/{len(c)} = {sum(x['fav_won'] for x in c) / len(c):.3f}   ${paid:,.0f}, ${got:,.0f}, ${got - paid:+,.0f} ({(got - paid) / paid:+.1%})"
              f"   {max(each) / sum(each):.0%}")
        for lo, hi in ((0, 0.6), (0.6, 0.8), (0.8, 0.9), (0.9, 0.96), (0.96, 1.01)):
            b = [x for x in c if lo <= x["fav"] < hi]
            if b: print(f"           favourite at {lo:.2f}-{hi:.2f}: {len(b):3d} events, mean price {statistics.mean(x['fav'] for x in b):.3f}, won {sum(x['fav_won'] for x in b) / len(b):.3f}; "
                        f"takers after paid ${sum(x['paid'] for x in b):,.0f}, result ${sum(x['got'] - x['paid'] for x in b):+,.0f}")

table(rows, "ALL SETTLED EVENTS")
table([r for r in rows if r["fee"]], "EVENTS WITH THE TAKER FEE ON")
recent = sorted({r["pub"] for r in rows})[-8:]
table([r for r in rows if r["pub"] in recent], "THE LAST 8 WEEKS")

for label, rs in (("ALL", rows), ("LAST 8 WEEKS", [r for r in rows if r["pub"] in recent])):
    wk = len({r["pub"] for r in rs})
    print(f"\nWINNER'S YES TRADED UNDER 0.95 AFTER THE FEE, before publication, {label} ({len(rs)} events, {wk} weeks), dollars a week")
    for k, name in enumerate(STRETCH):
        buy = sum(r["cheap_buy"][k] for r in rs); gain = sum(r["cheap_gain"][k] for r in rs); sell = sum(r["cheap_sell"][k] for r in rs)
        top = max(rs, key=lambda r: r["cheap_gain"][k])
        print(f"  {name:18s} taker buys ${buy / wk:8,.0f} a week (hindsight gain ${gain / wk:7,.0f} a week, largest event {top['cheap_gain'][k] / gain if gain else 0:.0%}), "
              f"taker sells ${sell / wk:8,.0f} a week; events with any taker buy {sum(1 for r in rs if r['cheap_buy'][k] > 0)}")
