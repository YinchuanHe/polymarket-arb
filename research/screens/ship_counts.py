"""Screen (idea 45): weekly ship-count markets against the IMF PortWatch daily transit calls they settle on.
Usage: ship_counts.py OUTDIR [WEEKS]     (read requests only; WEEKS = settled weeks a series, default 8;
                                          writes ship_counts.json and ship_counts.txt into OUTDIR)

Reads
  - Gamma: the events of the five weekly series (rules, ladders, outcomes, when each market closed)
  - IMF PortWatch's public ArcGIS layer Daily_Chokepoints_Data (the layer the rules' source page draws its chart from):
    n_total by day and chokepoint, and the layer's own "data last edited" time
  - Data API /v2/trades, taker fills only
The layer keeps no publication time per day. What can be established is one fact a run: when the layer was last
edited and the latest date it holds. Past weeks are placed by that same lag (PUB = week's last day + the lag seen
now), which is an assumption, and by the tape: the first fill at 0.97 or more on the deciding rung after the week ended.
Every taker fill is read as a buy of one token (a sale of one side = a buy of the other at 1 - price)."""
import sys, json, re, time, collections, datetime as dt
import requests

OUT = sys.argv[1]; WEEKS = int(sys.argv[2]) if len(sys.argv) > 2 else 8
G, DATA = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com/v2"
PW = "https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/Daily_Chokepoints_Data/FeatureServer/0"
SERIES = {"ships-transit-the-strait-of-hormuz": "Strait of Hormuz", "weekly-total-bab-el-mandeb-strait": "Bab el-Mandeb Strait",
          "weekly-total-suez-canal": "Suez Canal", "weekly-total-panama-canal": "Panama Canal", "weekly-total-malacca-strait": "Malacca Strait"}
UTC = dt.timezone.utc; s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"

def get(url, **params):
    for a in range(5):
        try:
            r = s.get(url, params=params, timeout=90)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    raise SystemExit(f"no answer from {url}")

def ts(x): return dt.datetime.fromisoformat(x.replace("Z", "+00:00").replace(" ", "T").replace("+00", "+00:00").replace("+00:00:00", "+00:00")).timestamp()
def day(x): return dt.datetime.strptime(x, "%B %d, %Y").date()
def stamp(t): return dt.datetime.fromtimestamp(t, UTC).strftime("%a %m-%d %H:%M")
lines = []
def say(x=""): lines.append(x); print(x, flush=True)

# the source: when it was last edited, what it holds
edited = get(PW, f="json")["editingInfo"]["dataLastEditDate"] / 1000
rows = get(PW + "/query", where="portname IN ('" + "','".join(SERIES.values()) + "') AND date >= DATE '2026-01-01'", outFields="date,portname,n_total",
           orderByFields="date", resultRecordCount=10000, f="json")["features"]
count = collections.defaultdict(dict)
for r in rows: count[r["attributes"]["portname"]][dt.date.fromisoformat(r["attributes"]["date"])] = r["attributes"]["n_total"]
latest = max(max(d) for d in count.values())
LAG = edited - dt.datetime.combine(latest + dt.timedelta(days=1), dt.time(), UTC).timestamp()      # from the end of the last day held to the edit
say(f"PortWatch layer at {stamp(time.time())} UTC: last edited {stamp(edited)} UTC, latest date held {latest} ({latest:%a}) for all five; "
    f"so the newest day was {LAG / 3600:.0f} h old when it appeared and the layer has not changed in {(time.time() - edited) / 86400:.1f} days.")

def ladder(e):
    """(label, lo, hi, market) for each market of a week: Yes pays if lo <= total <= hi."""
    out = []
    for m in e["markets"]:
        g = m["groupItemTitle"]; a = [int(x) for x in re.findall(r"\d+", g.replace(",", ""))]
        out.append((g, 0 if g[0] == "<" else a[0], a[0] - 1 if g[0] == "<" else a[1] if len(a) > 1 else 10 ** 9, m))
    return out

result, tot = {"edited": edited, "latest": str(latest), "weeks": []}, collections.defaultdict(lambda: [0, 0.0, 0.0, 0, 0.0, 0.0])
PHASES = ("week's last 3 days", "week over, before PUB", "after PUB"); timed = []
for slug, port in SERIES.items():
    events = sorted((e for c in ("true", "false") for e in get(G + "/events", series_slug=slug, closed=c, limit=100)), key=lambda e: e["endDate"])
    for e in [e for e in events if not e["closed"]]:
        a, b = [day(x) for x in re.findall(r"from (\w+ \d+, \d{4}),? (?:to|through) (\w+ \d+, \d{4})", e["description"])[0]]
        have = sum(1 for k in range((b - a).days + 1) if a + dt.timedelta(days=k) in count[port])
        say(f"OPEN {port}, {a} to {b}: {have} of 7 days published; still taking orders: {sum(bool(m.get('acceptingOrders')) for m in e['markets'])} of {len(e['markets'])} markets; week volume ${float(e.get('volume') or 0):,.0f}")
    say(f"{port}: settled weeks")
    for e in [e for e in events if e["closed"]][-WEEKS:]:
        a, b = [day(x) for x in re.findall(r"from (\w+ \d+, \d{4}),? (?:to|through) (\w+ \d+, \d{4})", e["description"])[0]]
        total = sum(count[port].get(a + dt.timedelta(days=k), 0) for k in range((b - a).days + 1)); lad = ladder(e)
        end = dt.datetime.combine(b + dt.timedelta(days=1), dt.time(), UTC).timestamp(); pub = end + LAG
        closed = max(ts(m["closedTime"]) for m in e["markets"])
        won = {}                                                    # token id -> (pays 1?, market, label, is the Yes side)
        agree = True
        for g, lo, hi, m in lad:
            ids, px = json.loads(m["clobTokenIds"]), json.loads(m["outcomePrices"])
            won[ids[0]] = (px[0] == "1", m, g, True); won[ids[1]] = (px[1] == "1", m, g, False)
            agree &= (lo <= total <= hi) == (px[0] == "1")
        yes = [g for g, lo, hi, m in lad if lo <= total <= hi]
        decide = {m["conditionId"] for g, lo, hi, m in lad if g in (yes[-1:] + [x[0] for x in lad if x[0] not in yes][:1])}   # the rungs either side of the total
        trades, cursor = [], None
        while True:
            j = get(DATA + "/trades", condition=",".join(m["conditionId"] for m in e["markets"]), limit=500, takerOnly="true", **({"cursor": cursor} if cursor else {}))
            trades += j["data"]; cursor = j["pagination"].get("next_cursor")
            if not cursor or not j["data"]: break
        ph, first_sure = collections.defaultdict(lambda: [0, 0.0, 0.0, 0, 0.0, 0.0]), None       # fills, $, takers' P&L, winner<0.90 fills, $, P&L
        for t in sorted(trades, key=lambda t: t["timestamp"]):
            pays, m, g, _ = won[t["token_id"]]; p = t["price"]
            if t["side"] == "SELL": pays, p = not pays, 1 - p
            rate = (m.get("feeSchedule") or {}).get("rate", 0) if m.get("feesEnabled") else 0
            pnl = (pays - p - rate * p * (1 - p)) * t["size"]
            if b == latest: timed.append((t["timestamp"] - edited, pays, p, t["size"], pnl, t["proxy_wallet"]))    # the one week whose publication time is known
            if pays and p >= 0.97 and t["timestamp"] > end and m["conditionId"] in decide and first_sure is None: first_sure = t["timestamp"]
            k = PHASES[2] if t["timestamp"] >= pub else PHASES[1] if t["timestamp"] >= end else PHASES[0] if t["timestamp"] >= end - 3 * 86400 else None
            if k is None: continue
            for r in (ph[k], tot[k]):
                r[0] += 1; r[1] += p * t["size"]; r[2] += pnl
                if pays and p < 0.90: r[3] += 1; r[4] += p * t["size"]; r[5] += pnl
        say(f"  {a:%m-%d} to {b:%m-%d}: total {total} -> Yes on {yes or 'none'}{'' if agree else '  (DISAGREES with how the markets resolved)'}; closed {stamp(closed)}; "
            f"PUB assumed {stamp(pub)}; first 0.97+ fill on a deciding rung after the week: {stamp(first_sure) if first_sure else 'none'}")
        for k in PHASES:
            r = ph[k]; say(f"      {k:<22} {r[0]:>4} taker fills ${r[1]:>7,.0f}, takers' P&L ${r[2]:>+7,.0f};  winning side bought below 0.90: {r[3]:>3} fills ${r[4]:>6,.0f} (P&L ${r[5]:>+6,.0f})")
        result["weeks"].append({"series": slug, "from": str(a), "to": str(b), "total": total, "yes": yes, "agree": agree, "closed": closed, "pub_assumed": pub, "first_sure": first_sure, "phases": dict(ph)})
weeks = len(result["weeks"])
say(f"ALL {weeks} settled weeks (5 series)")
for k in PHASES:
    r = tot[k]; say(f"      {k:<22} {r[0]:>5} taker fills ${r[1]:>8,.0f}, takers' P&L ${r[2]:>+7,.0f};  winning side bought below 0.90: {r[3]:>4} fills ${r[4]:>7,.0f} (P&L ${r[5]:>+6,.0f}) = ${r[4] / weeks:,.0f} a series-week")
gaps = [w["first_sure"] - w["pub_assumed"] for w in result["weeks"] if w["first_sure"]]
say(f"first 0.97+ fill minus assumed PUB, hours, over {len(gaps)} weeks: " + ", ".join(f"{g / 3600:+.1f}" for g in sorted(gaps)))
# the one publication this run can time: fills of the winning side around the layer's edit (wallets counted, not kept)
say(f"Around the layer edit of {stamp(edited)} UTC, week ending {latest}, five series together (seconds from the edit; buys of the side that won):")
for lo, hi in ((-3600, -60), (-60, 0), (0, 10), (10, 60), (60, 1800), (1800, 4 * 3600)):
    x = [r for r in timed if lo <= r[0] < hi and r[1]]; usd = collections.Counter()
    for r in x: usd[r[5]] += r[2] * r[3]
    say(f"      {lo:>6} to {hi:<6} s: {len(x):>3} fills ${sum(usd.values()):>6,.0f}, gain after fees ${sum(r[4] for r in x):>5,.0f}; below 0.90: ${sum(r[2] * r[3] for r in x if r[2] < 0.90):>5,.0f}; "
        f"{len(usd)} wallets, the largest {max(usd.values()) / sum(usd.values()) if usd else 0:.0%} of the dollars")
    result.setdefault("timed", []).append({"from_s": lo, "to_s": hi, "fills": len(x), "usd": sum(usd.values()), "gain": sum(r[4] for r in x), "wallets": len(usd)})
result["total"] = dict(tot)
json.dump(result, open(OUT + "/ship_counts.json", "w"), indent=1)
open(OUT + "/ship_counts.txt", "w").write("\n".join(lines) + "\n")
