"""Screen: daily index and share "up or down" markets against an outside price. Usage: index_updown.py OUTDIR [DAYS]
Pulls (public data, cached in OUTDIR): the Gamma series and their closed events of the last DAYS days, the taker trade
tape of each resolved market, Yahoo 5-minute and daily bars of each underlying, live books of the open markets and the
perpetuals' index next to Yahoo's last price. The perpetuals API serves no index history, hence Yahoo for the past."""
import sys, json, time, os, re, threading, datetime as dt, requests
from concurrent.futures import ThreadPoolExecutor
OUT = sys.argv[1]; DAYS = int(sys.argv[2]) if len(sys.argv) > 2 else 28; loc = threading.local()
G, D, C, P, Y = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com", "https://clob.polymarket.com", "https://api.perpetuals.polymarket.com/v1/info", "https://query1.finance.yahoo.com/v8/finance/chart/"
# underlying of a series slug -> (Yahoo symbol, perpetual symbol or None)
UND = {"spx": ("^GSPC", "SP500-USD"), "spy": ("SPY", "SP500-USD"), "ndx": ("^NDX", "NAS100-USD"), "russell-2000": ("^RUT", None), "dow-jones": ("^DJI", None), "usa500": ("^GSPC", "SP500-USD"), "usa100": ("^NDX", "NAS100-USD"),
       "usa30": ("^DJI", None), "googl": ("GOOGL", "GOOG-USD"), "open": ("OPEN", None), "nflx": ("NFLX", None),
       **{k: (k.upper(), k.upper() + "-USD") for k in "nvda tsla aapl amzn msft meta pltr rklb hood coin mu ewy spcx mstr crcl intc".split()}}
KIND = re.compile(r"^(.+?)-(daily-up-or-down|daily-up-down|open-daily-up-or-down|daily-close-uo|multi-strikes-weekly|up-or-down-15m|up-or-down-1h)$")
def ses():
    if not hasattr(loc, "s"): loc.s = requests.Session(); loc.s.headers["User-Agent"] = "research-screen/0.1"
    return loc.s
def get(url, params=None, post=None):
    for a in range(6):
        try:
            r = ses().post(url, json=post, timeout=40) if post is not None else ses().get(url, params=params, timeout=40)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None
def cached(name, make):
    path = f"{OUT}/{name}.json"
    if not os.path.exists(path): json.dump(make(), open(path, "w"))
    return json.load(open(path))
def series():
    out, off = [], 0
    while off < 4000:
        page = get(G + "/series", {"limit": 50, "offset": off, "order": "volume24hr", "ascending": "false"}) or []
        out += [{"slug": x["slug"], "title": x.get("title"), "rec": x.get("recurrence")} for x in page if KIND.match(x.get("slug") or "") and KIND.match(x["slug"]).group(1) in UND]
        off += len(page)
        if len(page) < 50: break
    return out
def events(slug):
    since, rows, off = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=DAYS)).strftime("%Y-%m-%dT00:00:00Z"), [], 0
    while True:
        page = get(G + "/events", {"series_slug": slug, "closed": "true", "end_date_min": since, "limit": 100, "offset": off, "order": "endDate", "ascending": "false"}) or []
        for e in page:
            for m in e.get("markets") or []:
                rows.append({"series": slug, "event": e["slug"], "q": m.get("question"), "item": m.get("groupItemTitle"), "cond": m["conditionId"], "end": m.get("endDate"), "start": m.get("startDate"), "closed": m.get("closedTime"),
                             "outcomes": json.loads(m.get("outcomes") or "[]"), "px": json.loads(m.get("outcomePrices") or "[]"), "vol": float(m.get("volume") or 0), "fee": (m.get("feeSchedule") or {}).get("rate") if m.get("feesEnabled") else 0,
                             "min": m.get("orderMinSize"), "tick": m.get("orderPriceMinTickSize"), "source": m.get("resolutionSource"), "desc": (m.get("description") or e.get("description") or "")[:1500]})
        off += len(page)
        if len(page) < 100: return rows
def trades(m):
    path = f"{OUT}/trades/{m['cond']}.json"
    if os.path.exists(path): return 1
    rows, cursor = [], None
    for _ in range(60):
        j = get(D + "/v2/trades", {"condition": m["cond"], "limit": 1000, **({"cursor": cursor} if cursor else {})})
        if j is None: return 0
        rows += [(x["timestamp"], x["outcome_index"], x["side"], x["price"], x["size"]) for x in j["data"]]
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not (j.get("pagination") or {}).get("has_more") or not cursor: break
    json.dump(rows, open(path, "w")); return 1
def yahoo(sym):
    out = {}
    for key, iv, rg, ext in (("m5", "5m", "1mo", "false"), ("x5", "5m", "1mo", "true"), ("m1", "1m", "7d", "false"), ("d1", "1d", "3mo", "false")):  # x5 adds pre- and post-market bars (shares only)
        j = get(Y + requests.utils.quote(sym), {"interval": iv, "range": rg, "includePrePost": ext}); time.sleep(0.5)
        res = ((j or {}).get("chart") or {}).get("result") or [None]
        if not res[0] or "timestamp" not in res[0]: out[key] = []; continue
        q = res[0]["indicators"]["quote"][0]; out[key] = [(t, o, c) for t, o, c in zip(res[0]["timestamp"], q["open"], q["close"]) if c is not None]
        out["last"] = res[0]["meta"].get("regularMarketPrice")
    return out
def live():  # open markets of the same series: book, minimum order, fee; the perpetual index beside Yahoo's last price
    rows = []
    for s in S:
        for e in get(G + "/events", {"series_slug": s["slug"], "closed": "false", "active": "true", "limit": 50}) or []:
            for m in e.get("markets") or []:
                if m.get("closed") or not m.get("clobTokenIds"): continue
                rows.append({"series": s["slug"], "q": m.get("question"), "end": m.get("endDate"), "tok": json.loads(m["clobTokenIds"]), "min": m.get("orderMinSize"), "fee": (m.get("feeSchedule") or {}).get("rate") if m.get("feesEnabled") else 0, "v24": m.get("volume24hr") or 0})
    toks = [t for r in rows for t in r["tok"]]; books = {}
    for i in range(0, len(toks), 100):
        for b in get(C + "/books", post=[{"token_id": t} for t in toks[i:i + 100]]) or []: books[b["asset_id"]] = {"bids": b.get("bids") or [], "asks": b.get("asks") or []}
    for r in rows: r["books"] = [books.get(t) for t in r["tok"]]
    tick = {t["symbol"]: t for t in get(P + "/tickers") or []}
    return {"at": int(time.time()), "markets": rows, "perp": {k: {"index": tick[v[1]]["index_price"], "mark": tick[v[1]]["mark_price"], "yahoo_last": PX[v[0]].get("last")} for k, v in UND.items() if v[1] in tick and v[0] in PX}}
os.makedirs(OUT + "/trades", exist_ok=True)
S = cached("series", series); print("series", len(S), flush=True)
M = cached("markets", lambda: [m for s in S for m in events(s["slug"])]); print("closed markets", len(M), flush=True)
res = [m for m in M if sorted(m["px"]) == ["0", "1"] and m["vol"] > 0]
with ThreadPoolExecutor(4) as ex: print("tapes", sum(ex.map(trades, res)), "of", len(res), flush=True)
PX = cached("prices", lambda: {sym: yahoo(sym) for sym in sorted({v[0] for v in UND.values()})})
for sym in [k for k, v in PX.items() if not (v["m5"] and v["x5"] and v["d1"])]: PX[sym] = yahoo(sym); json.dump(PX, open(OUT + "/prices.json", "w"))  # Yahoo sometimes refuses; a rerun fills the gaps
print("underlyings with 5-minute bars", sum(bool(v["m5"]) for v in PX.values()), "of", len(PX), flush=True)
L = cached("live", live); print("open markets", len(L["markets"]))
