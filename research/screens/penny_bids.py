"""Screen (idea 66): resting penny bids on long shots in large multi-outcome events, sold on a later pop.
Usage: penny_bids.py OUTDIR [EVENTS=16] [TAPE_DAYS=14]     (read requests only; writes penny_bids.json and penny_bids.txt)

Reads
  - Gamma /events?closed=false&order=volume: the EVENTS largest open neg-risk events with 15 or more outcomes (2028 nominee
    and president, league champions, leaders), with their closed outcomes (eliminated, resolved No)
  - Data API /v2/prices-history interval=max, daily: each outcome's Yes midpoint for its whole life
  - CLOB POST /books: one snapshot of each open outcome's Yes book (the queue at 5c and under, and the spread)
  - Data API /v2/trades takerOnly, last TAPE_DAYS days, outcomes now at 6c or under: takers who sold Yes (or bought No,
    the same book) at 5c or less in Yes terms, which is what hits a resting penny bid. No wallets are read.
(b) What a penny bid became: every outcome and day with the daily midpoint from 1c to 5c counts as one bid FILLED AT THE
BID, the midpoint minus half the outcome's spread now (closed outcomes: the median half spread). A real bid fills only when
somebody sells to it, so counting every day as a fill flatters it. The bid side later is the later daily midpoint minus
the same half spread. "Doubled": that bid side reached twice the entry within the horizon, so a resting sale at twice
the entry had filled (no fee). The rule costed: sell at double when reached, otherwise hit the horizon's last bid and pay
the taker fee (0 if resolved No by then). The same rule is costed on the tape's real fills in (a), over 7 days.
Daily midpoints miss pops inside a day; outcome-days of one outcome are not independent, so first days are shown too."""
import sys, json, time, bisect, collections, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import requests

OUT = sys.argv[1]; EVENTS = int(sys.argv[2]) if len(sys.argv) > 2 else 16; TAPE_DAYS = int(sys.argv[3]) if len(sys.argv) > 3 else 14
G, C, D = "https://gamma-api.polymarket.com", "https://clob.polymarket.com", "https://data-api.polymarket.com/v2"
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
NOW = dt.datetime.now(dt.timezone.utc); T1 = int(NOW.timestamp()); T0 = T1 - TAPE_DAYS * 86400; DAY = 86400
lines = []
def say(x=""): lines.append(x); print(x, flush=True)
def get(url, params=None, post=None):
    for a in range(5):
        try:
            r = s.post(url, json=post, timeout=90) if post is not None else s.get(url, params=params, timeout=90)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None
med = lambda xs: sorted(xs)[len(xs) // 2] if xs else float("nan")

ev = [e for off in (0, 100) for e in get(G + "/events", {"closed": "false", "order": "volume", "ascending": "false", "limit": 100, "offset": off}) or []]
ev = [e for e in ev if e.get("negRisk") and len(e.get("markets") or []) >= 15][:EVENTS]
M = {}
for e in ev:
    for m in e["markets"]:
        if not m.get("clobTokenIds"): continue
        px = json.loads(m.get("outcomePrices") or "[]")
        M[m["conditionId"]] = dict(event=e["slug"], slug=m["slug"], cid=m["conditionId"], yes=json.loads(m["clobTokenIds"])[0], closed=bool(m.get("closed")), won=bool(px) and px[0] == "1",
                                   fee=float((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0.0, open=bool(m.get("acceptingOrders")) and not m.get("closed"))
say(f"Read {NOW:%Y-%m-%d %H:%M} UTC. {len(ev)} events, {len(M)} outcomes ({sum(m['closed'] for m in M.values())} closed, {sum(m['closed'] and m['won'] for m in M.values())} of them Yes); "
    f"event volume ${sum(float(e.get('volume24hr') or 0) for e in ev):,.0f} in 24h; taker fee on {sum(m['fee'] > 0 for m in M.values())} outcomes.")

# the book now: spread, and the queue a new bid at 5c or under joins
live = [m for m in M.values() if m["open"]]; books = {}
for i in range(0, len(live), 300):
    for b in get(C + "/books", post=[{"token_id": m["yes"]} for m in live[i:i + 300]]) or []: books[b["asset_id"]] = b
for m in live:
    b = books.get(m["yes"]) or {}
    m["bids"] = sorted(((float(x["price"]), float(x["size"])) for x in b.get("bids") or []), reverse=True); asks = sorted(float(x["price"]) for x in b.get("asks") or [])
    m["bid"], m["ask"] = (m["bids"][0][0] if m["bids"] else 0.0), (asks[0] if asks else 1.0)
half = med([(m["ask"] - m["bid"]) / 2 for m in live if 0.01 <= m["bid"] <= 0.05])
for m in M.values(): m["hs"] = min(max((m["ask"] - m["bid"]) / 2, 0.0005), 0.01) if m.get("bids") and m["ask"] < 1 else half

def daily(m):
    h = (get(D + "/prices-history", {"token_id": m["yes"], "interval": "max", "bucket_seconds": DAY, "limit": 10000}) or {}).get("data") or []
    return m["cid"], sorted((x["timestamp"], x["price"]) for x in h if x.get("resolution_seconds") == DAY)
def tape(cids):
    got, cursor = [], None
    while True:
        j = get(D + "/trades", {"condition": ",".join(cids), "limit": 500, "takerOnly": "true", "_": T1, **({"cursor": cursor} if cursor else {})}) or {}
        data = j.get("data") or []
        for x in data:      # Yes terms; kept: the taker sold Yes at 5c or less
            yes = x["outcome_index"] == 0; p = x["price"] if yes else 1 - x["price"]
            if x["timestamp"] >= T0 and (x["side"] == "BUY") != yes and p <= 0.05 + 1e-9: got.append((x["timestamp"], x["condition_id"], p, x["size"]))
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not data or data[-1]["timestamp"] < T0 or not cursor: return got
cheap = [m["cid"] for m in live if m["bid"] <= 0.06]
with ThreadPoolExecutor(6) as ex:
    hist = dict(ex.map(daily, M.values()))
    fills = [f for part in ex.map(tape, [cheap[i:i + 10] for i in range(0, len(cheap), 10)]) for f in part]

# (b) what a bid at 1c to 5c became
def fee(m, p): return m["fee"] * p * (1 - p)
H = (7, 30, 90); rec = []       # one record an outcome-day: event, outcome, entry, first day?, then per horizon (doubled, halved, resolved No, return) or None
for m in M.values():
    P = hist.get(m["cid"]) or []; first = True
    for i, (t, p) in enumerate(P):
        if not 0.01 <= p <= 0.05: continue
        row, top, j = [], 0.0, i + 1
        for h in H:
            while j < len(P) and P[j][0] <= t + h * DAY: top = max(top, P[j][1] - m["hs"]); j += 1
            ended = m["closed"] and j == len(P)                     # the outcome resolved inside the horizon
            if not ended and (not P or P[-1][0] < t + h * DAY): row.append(None); continue
            last = (1.0 if m["won"] else 0.0) if ended else max(P[j - 1][1] - m["hs"], 0.0)
            if ended and m["won"]: top = 1.0
            e = p - m["hs"]; doubled = top >= 2 * e; out = 2 * e if doubled else last - (0 if ended else fee(m, last))
            row.append((doubled, last <= e / 2, ended and not m["won"], out / e - 1))
        rec.append((m["event"], m["cid"], p, first, row)); first = False
def show(name, g):
    out = f"  {name:<44} {len(g):>7} outcome-days, {len({r[1] for r in g}):>4} outcomes |"
    for k, h in enumerate(H):
        x = [r[4][k] for r in g if r[4][k] is not None]
        out += f" {h:>2}d: n {len(x):>6} doubled {sum(a[0] for a in x) / max(len(x), 1):>4.0%} half or less {sum(a[1] for a in x) / max(len(x), 1):>4.0%} resolved No {sum(a[2] for a in x) / max(len(x), 1):>4.0%} return {sum(a[3] for a in x) / max(len(x), 1):>+5.0%} |"
    say(out)
say(); say(f"(b) A bid filled at the bid side of the daily midpoint (midpoint 1c to 5c, half spread now: median {100 * half:.2f}c). Return = resting sale at double if the bid side got there, else the horizon's last bid less the fee:")
show("all outcome-days", rec); show("the first such day of each outcome", [r for r in rec if r[3]])
for lo, hi in ((0.01, 0.02), (0.02, 0.03), (0.03, 0.0501)): show(f"entry {100 * lo:.0f}c to {100 * hi:.0f}c", [r for r in rec if lo <= r[2] < hi])
for e in ev: show(e["slug"][:44], [r for r in rec if r[0] == e["slug"]])
x90 = [(r[0], r[4][2][3]) for r in rec if r[4][2] is not None]; by = collections.Counter(); win = collections.Counter()
for e, v in x90: by[e] += v; win[e] += max(v, 0)
if x90: say(f"  90-day return summed over outcome-days {sum(v for _, v in x90):+,.0f} bid-units; the gains come {max(win.values()) / max(sum(win.values()), 1e-9):.0%} from {max(win, key=win.get)[:40]}; without that event the mean return is "
            f"{sum(v for e, v in x90 if e != max(win, key=win.get)) / max(sum(e != max(win, key=win.get) for e, _ in x90), 1):+.0%}")

# (a) takers selling at 5c or less, last TAPE_DAYS days
say(); say(f"(a) Takers who sold Yes at 5c or less, last {TAPE_DAYS} days, the {len(cheap)} open outcomes whose best bid is 6c or under:")
usd = sum(p * n for _, _, p, n in fills); per = collections.Counter(); per_e = collections.Counter()
for t, c, p, n in fills: per[c] += p * n; per_e[M[c]["event"]] += p * n
say(f"  {len(fills)} fills, ${usd:,.0f} = ${usd / TAPE_DAYS:,.0f} a day; {len(per)} of {len(cheap)} outcomes had any; median outcome with any ${med(list(per.values())) / TAPE_DAYS:.2f} a day and {med([sum(1 for f in fills if f[1] == c) for c in per]) / TAPE_DAYS:.1f} fills a day; "
    f"largest outcome {max(per.values(), default=0) / max(usd, 1):.0%}, largest event {max(per_e.values(), default=0) / max(usd, 1):.0%} ({max(per_e, key=per_e.get)[:36] if per_e else ''})")
ge, go, tc = collections.Counter(), collections.Counter(), 0.0
for lo, hi in ((0, 0.01), (0.01, 0.02), (0.02, 0.03), (0.03, 0.0501)):
    g = [f for f in fills if lo <= f[2] < hi]; old = [f for f in g if f[0] <= T1 - 8 * DAY]; dbl = hlf = 0; cost = gain = 0.0
    for t, c, p, n in old:      # the next seven daily midpoints after the fill's day
        P = hist.get(c) or []; k = bisect.bisect_right([u for u, _ in P], t); w = [q - M[c]["hs"] for _, q in P[k:k + 7]]
        if not w: continue
        dbl += max(w) >= 2 * p; hlf += w[-1] <= p / 2; last = max(w[-1], 0.0); cost += p * n; x = n * ((2 * p if max(w) >= 2 * p else last - fee(M[c], last)) - p); gain += x; ge[M[c]["event"]] += x; go[M[c]["slug"]] += x; tc += p * n
    say(f"  fill price {100 * lo:.0f}c to {100 * hi:.0f}c: {len(g):>6} fills ${sum(p * n for _, _, p, n in g):>9,.0f} (${sum(p * n for _, _, p, n in g) / TAPE_DAYS:>7,.0f} a day), median fill ${med([p * n for _, _, p, n in g]):.2f}; "
        f"of {len(old)} fills 8 or more days old: saleable at double within 7 days {dbl / max(len(old), 1):.1%}, bid at half or less after 7 days {hlf / max(len(old), 1):.1%}; all of them bought and sold by the rule: ${gain:+,.0f} on ${cost:,.0f} ({100 * gain / max(cost, 1):+.1f}%)")

worst, best = min(go, key=go.get), max(go, key=go.get)
say(f"  the rule on all fills 8 or more days old: ${sum(ge.values()):+,.0f} on ${tc:,.0f}; by event: " + ", ".join(f"{k[:24]} ${v:+,.0f}" for k, v in sorted(ge.items(), key=lambda kv: kv[1])[:4]) + f" ... best {max(ge, key=ge.get)[:24]} ${max(ge.values()):+,.0f}; "
    f"worst outcome {worst[:40]} ${go[worst]:+,.0f}, best outcome {best[:40]} ${go[best]:+,.0f}; {sum(v > 0 for v in go.values())} of {len(go)} outcomes ahead")

# (c) the queue now
say(); say("(c) The queue a new bid joins, outcomes whose best bid is 0.1c to 5c (dollars resting at that price or better, against the taker sells above):")
q = [m for m in live if 0.001 <= m["bid"] <= 0.05]
for lo, hi in ((0.001, 0.01), (0.01, 0.02), (0.02, 0.03), (0.03, 0.0501)):
    g = [m for m in q if lo <= m["bid"] < hi]
    if not g: continue
    at = [sum(p * n for p, n in m["bids"] if p >= m["bid"] - 1e-9) for m in g]; flow = [per[m["cid"]] / TAPE_DAYS for m in g]; wait = sorted(a / f if f else 9e9 for a, f in zip(at, flow))
    say(f"  best bid {100 * lo:.1f}c to {100 * hi:.0f}c: {len(g):>4} outcomes; resting at the best bid: median ${med(at):,.0f}, total ${sum(at):,.0f}; resting at 1c or better ${sum(p * n for m in g for p, n in m['bids'] if p >= 0.01):,.0f}; "
        f"taker sells median ${med(flow):.2f} a day, total ${sum(flow):,.0f} a day; days for the sells to clear the best bid: median {med(wait):,.0f}, a quarter under {wait[len(wait) // 4]:,.0f}; under 7 days in {sum(w <= 7 for w in wait)} outcomes")
tot_q = sum(p * n for m in q for p, n in m["bids"] if p <= 0.05)
say(f"  all bids at 5c or under in these {len(q)} outcomes: ${tot_q:,.0f} resting against ${usd / TAPE_DAYS:,.0f} a day sold to them = {tot_q / max(usd / TAPE_DAYS, 1):,.0f} days of selling")
json.dump({"at": NOW.isoformat(), "events": [e["slug"] for e in ev], "half_spread": half, "fills": len(fills), "fill_usd": usd,
           "records": [(e, p, f, row) for e, _, p, f, row in rec if f]}, open(OUT + "/penny_bids.json", "w"))
open(OUT + "/penny_bids.txt", "w").write("\n".join(lines) + "\n")
