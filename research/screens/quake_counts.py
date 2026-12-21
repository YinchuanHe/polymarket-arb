"""Screen (idea 63): weekly earthquake-count bins against a Poisson pace and the count so far.
Reads public Gamma /events (series 6pt5-earthquake-weekly and 5-5-earthquake), the USGS catalogue
(earthquake.usgs.gov/fdsnws/event/1/query, M5.5+ since 2016), CLOB /books and the Data API /v2/trades (taker fills).
Read requests only; wallets are counted through a short hash, never written.

  quake_counts.py OUTDIR [SINCE [UNTIL]]   SINCE = first window end date of the settled weeks to read (default 2026-06-01),
                                    UNTIL = the first end date left out (trial 45 reads the weeks before the screen's)
                                    -> usgs.csv, events.json, tape/, report.txt

Value of a bin at time t = P(lo - n <= X <= hi - n), X ~ Poisson(rate * days left), n = quakes of the window known at t
(origin time + 30 minutes), rate = all quakes of that magnitude from 2016-01-01 to the window's start / days (no look ahead).
The catalogue is read as it stands today: a magnitude revised across the line after a fill is seen with its final value.
Fills inside the hour after a qualifying quake are set aside (the model's 30-minute lag would misread them).
Taker fee a share = rate * p * (1 - p). "Edge" = model value less price less fee, for the side the taker took."""
import sys, os, re, json, math, time, bisect, hashlib, collections, datetime as dt, requests
from zoneinfo import ZoneInfo
OUT = sys.argv[1]; SINCE = sys.argv[2] if len(sys.argv) > 2 else "2026-06-01"; UNTIL = sys.argv[3] if len(sys.argv) > 3 else "9999"
G, DATA, CLOB, USGS = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com/v2", "https://clob.polymarket.com", "https://earthquake.usgs.gov/fdsnws/event/1/query"
SERIES = {"6pt5-earthquake-weekly": 6.5, "5-5-earthquake": 5.5}; EDGE, T0 = 0.03, dt.datetime(2016, 1, 1, tzinfo=dt.timezone.utc).timestamp()
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"; os.makedirs(f"{OUT}/tape", exist_ok=True)
P = []; pr = lambda *a: (P.append(" ".join(str(x) for x in a)), print(*a, flush=True))

def get(url, params=None, text=False):
    for a in range(5):
        try:
            r = s.get(url, params=params, timeout=90)
            if r.status_code == 200: return r.text if text else r.json()
            if r.status_code in (400, 404, 410): return None
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None
def pois_range(lo, hi, mu):                                            # P(lo <= X <= hi), X ~ Poisson(mu)
    if hi < 0: return 0.0
    if mu <= 0: return 1.0 if lo <= 0 <= hi else 0.0
    return sum(math.exp(-mu + k * math.log(mu) - math.lgamma(k + 1)) for k in range(max(lo, 0), min(hi, 400) + 1))

# the catalogue: one request, M5.5+ since 2016
f = f"{OUT}/usgs.csv"
if not os.path.exists(f): open(f, "w").write(get(USGS, {"format": "csv", "starttime": "2016-01-01", "minmagnitude": 5.5, "orderby": "time-asc"}, text=True) or "")
rows = [l.split(",") for l in open(f).read().splitlines()[1:]]
quakes = sorted((dt.datetime.fromisoformat(r[0].replace("Z", "+00:00")).timestamp(), float(r[4])) for r in rows if r[4])
times = {m: [t for t, mag in quakes if mag >= m] for m in SERIES.values()}
now = time.time(); pr(f"USGS M5.5+ since 2016: {len(quakes)} rows, last {dt.datetime.fromtimestamp(quakes[-1][0], dt.timezone.utc):%Y-%m-%d %H:%M}Z")
for m, ts in times.items():
    wk = collections.Counter(int((t - T0) // 604800) for t in ts); n = int((now - T0) // 604800); c = [wk.get(i, 0) for i in range(n)]; mean = sum(c) / n
    pr(f"  M{m}+: {len(ts)} quakes, {mean:.2f} a week, weekly variance / mean {sum((x - mean) ** 2 for x in c) / n / mean:.2f} (1.00 = Poisson);"
       f" last 52 weeks {sum(c[-52:]) / 52:.2f} a week; share of weeks with 0: seen {sum(x == 0 for x in c) / n:.3f}, Poisson {math.exp(-mean):.3f}")

def window(d):                                                         # the rules give the window in UTC (since November 2026) or in ET (before)
    m = re.search(r"between (\w+ \d+)(?:, (\d{4}))?, 12:00 AM (UTC|ET),? and (\w+ \d+), (\d{4}), 11:59 PM", d)
    if not m: return None
    tz = dt.timezone.utc if m.group(3) == "UTC" else ZoneInfo("America/New_York")
    b = dt.datetime.strptime(m.group(4) + " " + m.group(5), "%B %d %Y").replace(tzinfo=tz)
    a = dt.datetime.strptime(m.group(1) + " " + (m.group(2) or m.group(5)), "%B %d %Y").replace(tzinfo=tz)
    return a.timestamp(), (b + dt.timedelta(days=1)).timestamp()
evs = []
for slug, mag in SERIES.items():
    for e in get(G + "/events", {"series_slug": slug, "limit": 200}) or []:
        w = window(e.get("description") or "")
        if not w or (e["closed"] and e["endDate"][:10] < SINCE) or e["endDate"][:10] >= UNTIL: continue
        bins = []
        for m in e["markets"]:
            t = m["groupItemTitle"]; n = int(re.search(r"\d+", t).group())
            lo, hi = (0, n) if "≤" in t else (n + 1, 10 ** 6) if (">" in t or "more" in t) else (n, n)
            bins.append(dict(title=t, lo=lo, hi=hi, cond=m["conditionId"], tokens=json.loads(m["clobTokenIds"]), won=json.loads(m["outcomePrices"])[0] in ("1", "1.0"),
                             rate=(m.get("feeSchedule") or {}).get("rate", 0) if m.get("feesEnabled") else 0, vol24=float(m.get("volume24hr") or 0)))
        evs.append(dict(slug=e["slug"], mag=mag, closed=e["closed"], start=w[0], end=w[1], volume=float(e.get("volume") or 0), bins=sorted(bins, key=lambda b: b["lo"])))
json.dump(evs, open(f"{OUT}/events.json", "w"))

def value(ev, b, t):
    ts = times[ev["mag"]]; rate = bisect.bisect_left(ts, ev["start"]) / ((ev["start"] - T0) / 86400)            # quakes a day before the window
    n = bisect.bisect_right(ts, min(t, ev["end"]) - 1800) - bisect.bisect_left(ts, ev["start"]) if t > ev["start"] else 0
    left = max(0.0, ev["end"] - max(t, ev["start"])) / 86400
    return pois_range(b["lo"] - n, b["hi"] - n, rate * left), n, rate

# 1. open weeks: the book against the model, now
pr(f"\nOPEN WEEKS, read {dt.datetime.fromtimestamp(now, dt.timezone.utc):%Y-%m-%d %H:%M}Z: asks on both sides with model edge over {EDGE} after the fee")
for ev in [e for e in evs if not e["closed"]]:
    bk = {x["asset_id"]: x for x in s.post(CLOB + "/books", json=[{"token_id": t} for b in ev["bins"] for t in b["tokens"]], timeout=60).json()}
    usd = edge = 0; _, n, rate = value(ev, ev["bins"][0], now)
    pr(f"  {ev['slug'][:70]}: count so far {n}, rate {rate * 7:.2f} a week, days left {max(0, ev['end'] - max(now, ev['start'])) / 86400:.2f},"
       f" 24h volume ${sum(b['vol24'] for b in ev['bins']):,.0f}")
    for b in ev["bins"]:
        v, n, rate = value(ev, b, now); line = []
        for side, val in ((0, v), (1, 1 - v)):
            asks = sorted((float(o["price"]), float(o["size"])) for o in bk.get(b["tokens"][side], {}).get("asks", []))
            good = [(p, q) for p, q in asks if val - p - b["rate"] * p * (1 - p) > EDGE]
            usd += sum(p * q for p, q in good); edge += sum(q * (val - p - b["rate"] * p * (1 - p)) for p, q in good)
            line.append(f"{'YES' if side == 0 else 'NO'} ask {asks[0][0] if asks else '-'} x {asks[0][1] if asks else 0:.0f} (model {val:.3f}, over-edge ${sum(p * q for p, q in good):.0f})")
        pr(f"    {b['title']:>13}: " + " | ".join(line))
    pr(f"    -> dollars at asks over the edge ${usd:,.0f}, model edge ${edge:,.2f}")

# 2. settled weeks: taker fills against the model at the time, and what they made
def tape(ev):
    f = f"{OUT}/tape/{ev['slug']}.json"
    if os.path.exists(f): return json.load(open(f))
    conds, rows, cursor = [b["cond"] for b in ev["bins"]], [], None
    for _ in range(80):
        j = get(DATA + "/trades", {"condition": ",".join(conds), "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})}) or {}
        d = j.get("data") or []; cursor = (j.get("pagination") or {}).get("next_cursor")
        rows += [[x["timestamp"], conds.index(x["condition_id"]), x["side"], x["outcome_index"], x["price"], x["size"], hashlib.sha1(x["proxy_wallet"].encode()).hexdigest()[:10]] for x in d]
        if not d or not cursor or not (j.get("pagination") or {}).get("has_more"): break
    json.dump(rows, open(f, "w")); return rows
fills = []; read = agree = 0; settled = [e for e in evs if e["closed"]]
for ev in settled:
    ts = times[ev["mag"]]; final = bisect.bisect_left(ts, ev["end"]) - bisect.bisect_left(ts, ev["start"]); read += 1
    ok = [b["title"] for b in ev["bins"] if b["won"]] == [b["title"] for b in ev["bins"] if b["lo"] <= final <= b["hi"]]; agree += ok
    if not ok: pr(f"  settled differently from today's catalogue: {ev['slug'][:70]} catalogue count {final}, settled bin {[b['title'] for b in ev['bins'] if b['won']]}")
    for t, i, side, oi, price, size, w in tape(ev):
        b = ev["bins"][i]; v, n, _ = value(ev, b, t); v = v if oi == 0 else 1 - v; pay = float(b["won"] == (oi == 0)); fee = b["rate"] * price * (1 - price)
        k = bisect.bisect_right(ts, t); news = k > 0 and ev["start"] <= ts[k - 1] and t - ts[k - 1] < 3600 and ts[k - 1] < ev["end"]
        buy = side == "BUY"; days = (t - ev["start"]) / 86400
        when = "before the window" if days < 0 else "days 1-3" if days < 3 else "days 4-6" if days < 6 else "last day" if t < ev["end"] else "after the window"
        fills.append(dict(ev=ev["slug"], mag=ev["mag"], when=when, news=news, usd=price * size, w=w, model=size * ((v - price if buy else price - v) - fee),
                          made=size * ((pay - price if buy else price - pay) - fee), per=(v - price if buy else price - v) - fee, fee=size * fee))
nw = len({e["start"] for e in settled})
pr(f"\nSETTLED WEEKS since {SINCE}: events {len(settled)} over {nw} weeks | settled bin = bin of today's catalogue count in {agree} of {read}"
   f" | taker fills {len(fills)} ${sum(x['usd'] for x in fills):,.0f} = ${sum(x['usd'] for x in fills) / (7 * nw):,.0f} a day | wallets {len({x['w'] for x in fills})}")
def block(name, g, maker=False):
    if not g: pr(f"  {name}: none"); return
    made = [(-(x["made"] + x["fee"]) if maker else x["made"]) for x in g]; model = sum(abs(x["model"]) + (x["fee"] if maker else 0) for x in g) if maker else sum(x["model"] for x in g)
    by = collections.Counter()
    for x, m in zip(g, made): by[x["ev"]] += x["usd"]
    win = collections.Counter()
    for x, m in zip(g, made): win[x["ev"]] += m
    pr(f"  {name}: fills {len(g)} ${sum(x['usd'] for x in g):,.0f} (${sum(x['usd'] for x in g) / nw:,.0f} a week) | model edge ${model:,.0f} | made at settlement ${sum(made):,.0f}"
       f" | events {len(by)}, largest event {100 * max(by.values()) / sum(by.values()):.0f}% of dollars, best event ${max(win.values()):,.0f}, worst ${min(win.values()):,.0f}, events up {sum(v > 0 for v in win.values())}"
       f" | a week: mean ${sum(made) / nw:,.0f}, standard error ${(sum((win.get(e, 0) - sum(made) / nw) ** 2 for e in {y['ev'] for y in fills if y['mag'] == g[0]['mag']}) / nw / (nw - 1)) ** .5:,.0f}"
       f" | wallets {len({x['w'] for x in g})}, top 5 wallets {100 * sum(sorted(collections.Counter({w: sum(x['usd'] for x in g if x['w'] == w) for w in {x['w'] for x in g}}).values())[-5:]) / sum(x['usd'] for x in g):.0f}% of dollars")
def weekly(name, g, maker=False):
    """Trial 45's measure: a week's return = dollars made over dollars staked; mean, t and halves over weeks by date."""
    start = {e["slug"]: e["start"] for e in settled}; usd = collections.Counter(); won = collections.Counter()
    for x in g: usd[x["ev"]] += x["usd"]; won[x["ev"]] += -(x["made"] + x["fee"]) if maker else x["made"]
    r = [won[e] / usd[e] for e in sorted(usd, key=start.get) if usd[e] > 0]
    if len(r) < 4: pr(f"    weekly return, {name}: {len(r)} weeks with a bet"); return
    m = sum(r) / len(r); se = (sum((x - m) ** 2 for x in r) / (len(r) - 1) / len(r)) ** .5; h = len(r) // 2
    pr(f"    weekly return, {name}: {len(r)} weeks with a bet | mean {100 * m:+.1f}% (se {100 * se:.1f}, t {m / se:+.2f}) | halves {100 * sum(r[:h]) / h:+.1f}%, "
       f"{100 * sum(r[h:]) / (len(r) - h):+.1f}% | weeks up {sum(x > 0 for x in r)} | largest week {100 * max(usd.values()) / sum(usd.values()):.0f}% of dollars staked")
for mag in SERIES.values():
    f = [x for x in fills if x["mag"] == mag]; quiet = [x for x in f if not x["news"]]
    weekly("taker had model edge over 0.03", [x for x in quiet if x["per"] > EDGE]); weekly("the resting side", [x for x in quiet if x["per"] < -EDGE], True)
    pr(f"M{mag}+: fills {len(f)} ${sum(x['usd'] for x in f):,.0f}; inside the hour after a qualifying quake (set aside): {len(f) - len(quiet)} fills ${sum(x['usd'] for x in f if x['news']):,.0f}")
    block(f"all quiet-time takers", quiet)
    block(f"taker had model edge over {EDGE} (what a model reader could have taken)", [x for x in quiet if x["per"] > EDGE])
    block(f"taker gave model edge over {EDGE} (the resting side's result, no fee)", [x for x in quiet if x["per"] < -EDGE], maker=True)
    for when in ("before the window", "days 1-3", "days 4-6", "last day", "after the window"):
        block(f"  {when}: taker had the edge", [x for x in quiet if x["per"] > EDGE and x["when"] == when])
        block(f"  {when}: resting side had the edge", [x for x in quiet if x["per"] < -EDGE and x["when"] == when], maker=True)
open(f"{OUT}/report.txt", "w").write("\n".join(P) + "\n")
