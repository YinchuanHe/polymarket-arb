"""Survey: what is new on Polymarket? Series created since SINCE, and families of new events outside any series.
Usage: new_series.py OUTDIR [SINCE]   (public Gamma only; writes new_series.json and new_series.txt)

Dollars a day. A series that recurs weekly or faster: the whole volume of its events that closed in the last 7 days, over 7
(one week's closings stand for one week's trading; the 24-hour volume of a live market that lives minutes is never used).
Anything else: the week's volume of its open events plus the volume of events that closed this week after living 8 days or less, over 7."""
import sys, json, re, time, statistics, collections, datetime as dt, requests
OUT = sys.argv[1]; SINCE = sys.argv[2] if len(sys.argv) > 2 else "2026-10-25"
G = "https://gamma-api.polymarket.com"; s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
NOW = dt.datetime.now(dt.timezone.utc); WEEK = (NOW - dt.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")

def get(path, **params):
    for a in range(5):
        try:
            r = s.get(G + path, params=params, timeout=90)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    return []

def pages(path, cap, stop=None, **params):
    out = []
    while len(out) < cap:
        page = get(path, limit=params.pop("limit", 100), offset=len(out), **params); out += page; time.sleep(0.25)
        if len(page) < 50 or (stop and stop(page[-1])): break
        params["limit"] = len(page)          # the server caps the page size; keep offsets aligned with what it gives
    return out

def t(x): return dt.datetime.fromisoformat(x.replace("Z", "+00:00")) if x else None
def num(x):
    try: return float(x or 0)
    except Exception: return 0.0

def week_volume(e):
    if not e.get("closed"): return num(e.get("volume1wk"))
    a, b = t(e.get("startDate") or e.get("createdAt")), t(e.get("endDate"))
    return num(e.get("volume")) if a and b and (b - a).days <= 8 else num(e.get("volume1wk"))

SHORT = ("5m", "15m", "hourly", "4h", "daily", "weekly")
def summarise(events, rec=None):
    """One row for a group of events: dollars and markets a day, spread, fee, rewards, and what it settles on."""
    closed = [e for e in events if e.get("closed")]; live = [e for e in events if not e.get("closed")]
    usd = sum(num(e.get("volume")) for e in closed) if rec in SHORT else sum(week_volume(e) for e in events)
    ms = [m for e in live for m in e.get("markets") or [] if not m.get("closed") and m.get("acceptingOrders")]   # unnamed placeholders carry reward rates and take no orders
    quoted = [m for m in ms if m.get("bestBid") and m.get("bestAsk")]
    fees = collections.Counter(((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0 for e in events for m in e.get("markets") or [])
    first = (closed or live or [{}])[0]; m0 = (first.get("markets") or [{}])[0]
    return {"usd_day": usd / 7, "closed_7d": len(closed), "open_events": len(live), "open_markets": len(ms),
            "markets_day": sum(len(e.get("markets") or []) for e in closed) / 7, "two_sided": len(quoted),
            "spread": round(statistics.median(m["bestAsk"] - m["bestBid"] for m in quoted), 3) if quoted else None,
            "fee": fees.most_common(1)[0][0] if fees else None, "fees": dict(fees),
            "rewards_day": sum(num(c.get("rewardsDailyRate")) for m in ms for c in m.get("clobRewards") or [] if (c.get("endDate") or "9") >= f"{NOW:%Y-%m-%d}"),
            "first_event": min((e.get("createdAt") or "9") for e in events)[:10] if events else None,
            "example": first.get("title"), "source": first.get("resolutionSource") or m0.get("resolutionSource") or "",
            "description": (first.get("description") or m0.get("description") or "")[:700]}

series = [x for x in pages("/series", 3000, lambda x: (x.get("createdAt") or "") < SINCE, limit=50, order="createdAt", ascending="false", exclude_events="true")
          if (x.get("createdAt") or "") >= SINCE]
print("series since", SINCE, len(series), flush=True)
rows = []
for i, x in enumerate(series):
    ev = pages("/events", 4000, series_id=x["id"], closed="true", end_date_min=WEEK, order="endDate", ascending="false")
    ev += pages("/events", 600, series_id=x["id"], closed="false", order="volume1wk", ascending="false")
    oldest = get("/events", series_id=x["id"], order="createdAt", ascending="true", limit=1)   # a series made now can wrap events made long ago
    rows.append({"slug": x["slug"], "title": x.get("title"), "rec": x.get("recurrence"), "created": x["createdAt"][:10], "total": num(x.get("volume")), **summarise(ev, x.get("recurrence")),
                 "first_event": (oldest[0].get("createdAt") or "")[:10] if oldest else None})
    if i % 25 == 0: print(i, x["slug"], len(ev), flush=True)

# Families outside any series: of the open events with the most volume this week (the server stops near 2,100), those created since SINCE
# with no series, grouped by their title with numbers, dates and names of months removed.
new = pages("/events", 2100, closed="false", order="volume1wk", ascending="false")
MONTHS = r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b"
def family(title): return " ".join(re.sub(r"[^a-z ]", " ", re.sub(MONTHS, " ", (title or "").lower())).split()[:4])
groups = collections.defaultdict(list)
for e in new:
    if not e.get("seriesSlug") and (e.get("createdAt") or "") >= SINCE: groups[family(e.get("title"))].append(e)
fams = [{"family": k, "events": len(v), **summarise(v)} for k, v in groups.items() if len(v) >= 3]
json.dump({"since": SINCE, "at": NOW.isoformat(), "series": rows, "families": fams, "new_open_events": len(new)}, open(OUT + "/new_series.json", "w"))

def line(r, name):
    return f"{name[:44]:44s} {r.get('rec') or '-':8s} {r.get('created') or r['first_event'] or '':10s} {r['usd_day']:10.0f} {r['markets_day']:7.1f} {r['open_markets']:5d} " \
           f"{'' if r['spread'] is None else r['spread']:>6} {r['fee'] if r['fee'] is not None else '':>5} {r['rewards_day']:7.0f}  {(r['source'] or r['description'][:90])[:90]}"
head = f"{'name':44s} {'recur':8s} {'created':10s} {'$ a day':>10s} {'mkts/d':>7s} {'open':>5s} {'spread':>6s} {'fee':>5s} {'rew/d':>7s}  settles on"
with open(OUT + "/new_series.txt", "w") as f:
    fresh = [r for r in rows if (r["first_event"] or "9") >= SINCE]; old = [r for r in rows if r not in fresh]
    f.write(f"Series created since {SINCE}: {len(rows)}. Taken {NOW:%Y-%m-%d %H:%M} UTC. The date shown is the series' first event.\n"
            f"\nNew: the first event is also since {SINCE} ({len(fresh)} series, ${sum(r['usd_day'] for r in fresh):,.0f} a day, {sum(r['usd_day'] > 0 for r in fresh)} with volume this week)\n{head}\n")
    for r in sorted(fresh, key=lambda r: -r["usd_day"])[:70]: f.write(line({**r, "created": r["first_event"]}, r["slug"]) + "\n")
    f.write(f"\nRegrouped: a new series around events that already existed ({len(old)} series, ${sum(r['usd_day'] for r in old):,.0f} a day)\n{head}\n")
    for r in sorted(old, key=lambda r: -r["usd_day"])[:25]: f.write(line({**r, "created": r["first_event"]}, r["slug"]) + "\n")
    f.write(f"\nBy recurrence: " + ", ".join(f"{k or 'none'} {n} (${sum(r['usd_day'] for r in rows if r['rec'] == k):,.0f} a day)" for k, n in collections.Counter(r["rec"] for r in rows).most_common()) + "\n")
    f.write(f"\nFamilies of 3 or more open events created since {SINCE} outside any series (from the {len(new)} open events with the most volume this week)\n{head}\n")
    for r in sorted(fams, key=lambda r: -r["usd_day"])[:40]: f.write(line(r, f"{r['family']} ({r['events']})") + "\n")
print(open(OUT + "/new_series.txt").read())
