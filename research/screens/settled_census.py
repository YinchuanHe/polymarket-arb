"""Collection for the settled-market screens: every settled market of a period outside the "Up or Down" recurring series.
Usage: settled_census.py OUTDIR [SINCE=2026-08-25] [MIN_VOLUME=0] [UNTIL]   (public Gamma only; writes settled.jsonl, one row a
market. With UNTIL the pull stops at that end date, so several stretches can be collected at once into separate directories.)

MIN_VOLUME is a floor on the dollars traded over a market's whole life, and it must stay at 0 for anything that measures
who won. Rounds 6 and 7 ran it at 5000 and that bent their numbers: a market that ends up near the result goes on
trading and clears the floor, one the result has left does not, so the kept markets are more often the ones whose cheap
side won (research/tails/PLAN_FLOOR.txt, reports/2026-12-31/volume-floor.txt). Without the floor a period is about ten
times as many markets, nearly all of them games; filter by tag after collecting, never by volume.

Pages Gamma /events?closed=true by end date, a day at a time from SINCE (Gamma serves no offset past about 2,000, so a full
window is split in two), with the tag "Up or Down" (102127) excluded, and keeps the
markets that are closed and have a 0/1 outcome. A row carries what the screens need and
nothing else: event and series slugs, tag labels, the market's slug, condition and token ids, its start, end and close times,
volume, fee, outcome, the list of UMA resolution states and whether it is one leg of a many-outcome event."""
import sys, json, time, datetime as dt, requests

OUT = sys.argv[1]; SINCE = sys.argv[2] if len(sys.argv) > 2 else "2026-08-25"; MINV = float(sys.argv[3]) if len(sys.argv) > 3 else 0.0
UNTIL = sys.argv[4] if len(sys.argv) > 4 else None
G = "https://gamma-api.polymarket.com"; s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"


def get(path, **params):
    for a in range(6):
        try:
            r = s.get(G + path, params=params, timeout=60)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None


def loads(x, default):
    try: return json.loads(x) if isinstance(x, str) else (x or default)
    except Exception: return default


n_events = n_rows = 0; seen = set(); STEP = 100; CAP = 2000   # Gamma serves no offset past about 2,000


def window(lo, hi, f):
    """Every closed event whose end date is in [lo, hi): paged, and split in two when the window holds more than CAP."""
    global n_events, n_rows
    events = []; offset = 0
    while True:
        page = get("/events", closed="true", end_date_min=lo.strftime(ISO), end_date_max=hi.strftime(ISO), exclude_tag_id=102127,
                   limit=STEP, offset=offset, order="endDate", ascending="false")
        if not page: break
        events += page; offset += STEP
        if len(page) < STEP: break
        if offset >= CAP:
            if hi - lo > dt.timedelta(minutes=10):
                mid = lo + (hi - lo) / 2; window(lo, mid, f); window(mid, hi, f); return
            print("window still full at ten minutes", lo, flush=True); break
    for e in events:
        if e["id"] in seen: continue
        seen.add(e["id"]); n_events += 1
        tags = [t.get("label") for t in e.get("tags") or []]
        series = (e.get("series") or [{}])[0].get("slug")
        for m in e.get("markets") or []:
            prices = loads(m.get("outcomePrices"), []); tokens = loads(m.get("clobTokenIds"), [])
            if not m.get("closed") or len(prices) != 2 or len(tokens) != 2: continue
            try: p = [float(x) for x in prices]
            except Exception: continue
            if sorted(p) != [0.0, 1.0] or float(m.get("volumeNum") or 0) < MINV: continue
            f.write(json.dumps({"event": e["slug"], "series": series, "tags": tags, "n_markets": len(e.get("markets") or []),
                                "slug": m["slug"], "cond": m["conditionId"], "tokens": tokens, "start": m.get("startDate"),
                                "end": m.get("endDate"), "closed": m.get("closedTime"), "uma_end": m.get("umaEndDate"),
                                "volume": float(m.get("volumeNum") or 0), "fee": (m.get("feeSchedule") or {}).get("rate") if m.get("feesEnabled") else 0,
                                "yes": p[0], "uma": loads(m.get("umaResolutionStatuses"), []), "neg_risk": bool(m.get("negRisk")),
                                "outcomes": loads(m.get("outcomes"), [])}) + "\n"); n_rows += 1


ISO = "%Y-%m-%dT%H:%M:%SZ"
lo = dt.datetime.strptime(SINCE, "%Y-%m-%d"); now = dt.datetime.utcnow()
stop = dt.datetime.strptime(UNTIL, "%Y-%m-%d") if UNTIL else now + dt.timedelta(days=1)
with open(OUT + "/settled.jsonl", "w") as f:
    while lo < stop:
        window(lo, lo + dt.timedelta(days=1), f); lo += dt.timedelta(days=1)
        print(lo.date(), n_events, n_rows, flush=True)
    if not UNTIL: window(lo, lo + dt.timedelta(days=1200), f)   # settled early: the end date is still ahead
print("events", n_events, "markets kept", n_rows)
