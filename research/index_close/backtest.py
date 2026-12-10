"""Trial 39 (PLAN.txt): in the ten minutes before the 16:00 New York close, the first taker buy at 0.90 or less of
the side the outside price favours, one share a market, held to resolution. Days before 2026-11-12 only.
Usage: backtest.py OUTDIR   (public data, cached in OUTDIR; outside price = Yahoo regular-session 5-minute bars)"""
import sys, json, time, os, re, bisect, statistics as S, collections, datetime as dt, requests
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor
OUT = sys.argv[1]; NY = ZoneInfo("America/New_York")
FIRST, BEFORE = "2026-09-01", "2026-11-12"  # FIRST is earlier than the 5-minute bars reach; days without bars drop out below
G, D, Y = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com", "https://query1.finance.yahoo.com/v8/finance/chart/"
UND = {"spx": "^GSPC", "spy": "SPY", "ndx": "^NDX", "russell-2000": "^RUT", "dow-jones": "^DJI", "googl": "GOOGL", "open": "OPEN", "nflx": "NFLX",
       **{k: k.upper() for k in "nvda tsla aapl amzn msft meta pltr rklb hood coin mu ewy spcx mstr crcl intc".split()}}
INDEX = ("spx", "spy", "ndx", "russell-2000", "dow-jones")
KIND = re.compile(r"^(.+?)-(daily-up-or-down|daily-up-down|daily-close-uo|multi-strikes-weekly)$")  # the four "close" kinds; not "open", not intraday
def get(url, params=None):
    for a in range(7):
        try:
            r = requests.get(url, params=params, headers={"User-Agent": "research-screen/0.1"}, timeout=40)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(2 + 4 * a)
    return None
def cached(name, make):
    path = f"{OUT}/{name}.json"
    if not os.path.exists(path): json.dump(make(), open(path, "w"))
    return json.load(open(path))
def series():
    out, off = [], 0
    while off < 4000:
        page = get(G + "/series", {"limit": 50, "offset": off, "order": "volume24hr", "ascending": "false"}) or []
        out += [x["slug"] for x in page if KIND.match(x.get("slug") or "") and KIND.match(x["slug"]).group(1) in UND]; off += len(page)
        if len(page) < 50: break
    return out
def markets():
    rows = []
    for slug in SER:
        off = 0
        while True:
            page = get(G + "/events", {"series_slug": slug, "closed": "true", "end_date_min": FIRST + "T00:00:00Z", "end_date_max": BEFORE + "T00:00:00Z", "limit": 100, "offset": off}) or []
            rows += [{"series": slug, "q": m.get("question"), "item": m.get("groupItemTitle"), "cond": m["conditionId"], "end": m.get("endDate"), "px": json.loads(m.get("outcomePrices") or "[]"),
                      "fee": (m.get("feeSchedule") or {}).get("rate") if m.get("feesEnabled") else 0} for e in page for m in e.get("markets") or [] if m.get("endDate")]
            off += len(page)
            if len(page) < 100: break
    return rows
def tape(m):  # taker rows only (the endpoint's default, same as takerOnly=true), oldest first
    path = f"{OUT}/trades/{m['cond']}.json"
    if os.path.exists(path): return 1
    rows, cursor = [], None
    for _ in range(80):
        j = get(D + "/v2/trades", {"condition": m["cond"], "limit": 1000, "takerOnly": "true", **({"cursor": cursor} if cursor else {})})
        if j is None: return 0
        rows += [(x["timestamp"], x["outcome_index"], x["side"], x["price"], x["size"]) for x in j["data"]]
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not (j.get("pagination") or {}).get("has_more") or not cursor: break
    json.dump(rows[::-1], open(path, "w")); return 1
def yahoo(sym):
    out = {}
    for key, iv, rg in (("m5", "5m", "60d"), ("d1", "1d", "6mo")):
        res = ((get(Y + requests.utils.quote(sym), {"interval": iv, "range": rg, "includePrePost": "false"}) or {}).get("chart") or {}).get("result") or [None]; time.sleep(1.5)
        q = res[0]["indicators"]["quote"][0] if res[0] and "timestamp" in res[0] else None
        out[key] = [(t, c) for t, c in zip(res[0]["timestamp"], q["close"]) if c is not None] if q else []
    return out
os.makedirs(OUT + "/trades", exist_ok=True)
SER = cached("series", series); M = cached("markets", markets)
day = lambda m: dt.datetime.strptime(m["end"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc).astimezone(NY).strftime("%Y-%m-%d")
M = [m for m in M if FIRST <= day(m) < BEFORE]; assert all(day(m) < BEFORE for m in M)
with ThreadPoolExecutor(4) as ex: got = sum(ex.map(tape, M))
PX = cached("prices", lambda: {s: yahoo(s) for s in sorted(set(UND.values()))})
for s in [k for k, v in PX.items() if not (v["m5"] and v["d1"])]: PX[s] = yahoo(s); json.dump(PX, open(OUT + "/prices.json", "w"))  # Yahoo sometimes refuses; a rerun fills the gaps
nyday = lambda t: dt.datetime.fromtimestamp(t, NY).strftime("%Y-%m-%d")
BAR = {s: sorted((t + 300, c) for t, c in v["m5"]) for s, v in PX.items()}  # (time the bar closed, its close)
DAY = {s: [(nyday(t), c) for t, c in v["d1"]] for s, v in PX.items()}
PREV = {s: {b[0]: a[1] for a, b in zip(v, v[1:])} for s, v in DAY.items()}; CLOSE = {s: dict(v) for s, v in DAY.items()}
drop, bets, nmk, disagree, kept = collections.Counter(), {"outside": [], "favourite": []}, collections.Counter(), 0, set()
for m in M:
    u, k = KIND.match(m["series"]).groups(); d = day(m); sym = UND[u]; strike = k in ("daily-close-uo", "multi-strikes-weekly")
    kind = ("index " if u in INDEX else "share ") + ("above strike" if strike else "up or down")
    if sorted(m["px"]) != ["0", "1"]: drop["not resolved to 0 or 1 (50-50, or never traded)"] += 1; continue
    try: T = json.load(open(f"{OUT}/trades/{m['cond']}.json"))
    except Exception: drop["no tape"] += 1; continue
    ref = float(re.sub(r"[^0-9.]", "", m["item"] or "") or 0) if strike else PREV[sym].get(d)
    if not ref: drop["no reference (prior close or strike)"] += 1; continue
    close = int(dt.datetime.strptime(d + " 16:00", "%Y-%m-%d %H:%M").replace(tzinfo=NY).timestamp()); b = BAR[sym]
    j = bisect.bisect_right(b, (close, 9e9)) - 1
    if j < 0 or close - b[j][0] >= 900: drop["no 5-minute bars that day (before the bars begin, or a Yahoo gap)"] += 1; continue
    nmk[kind] += 1; kept.add(d); disagree += d in CLOSE[sym] and (CLOSE[sym][d] > ref) != (m["px"][0] == "1"); done = set()
    for t, i, side, p, size in sorted(T, key=lambda x: x[0]):  # stable: trades in one second keep the tape's order
        if side != "BUY" or not close - 600 <= t < close or not 0 < p <= 0.90: continue
        j = bisect.bisect_right(b, (t, 9e9)) - 1; s = b[j][1] if j >= 0 and t - b[j][0] < 600 else None  # last bar closed at or before the trade
        fav = None if s is None or s == ref else (0 if s > ref else 1)
        for v, ok in (("outside", fav == i), ("favourite", p > 0.50)):
            if ok and v not in done: done.add(v); bets[v].append((d, kind, p, m["px"][i] == "1", (m["px"][i] == "1") - p - (m["fee"] or 0) * p * (1 - p), p * size))
days = sorted({day(m) for m in M}); used = sorted(kept)
print(f"Trial 39. Markets pulled: {len(M)} closed 'close' markets on {len(days)} days ({days[0]} to {days[-1]}), tapes {got}; 5-minute bars begin {nyday(min(b[0][0] for b in BAR.values() if b))}")
print(f"Markets kept: {sum(nmk.values())} on {len(used)} trading days ({used[0]} to {used[-1]}) {dict(nmk)}\nDropped: {dict(drop)}\nKept markets where Yahoo's daily close disagrees with the resolution (kept, not dropped): {disagree}")
def line(name, r):
    if not r: return print(f"{name:<34} no bets")
    n = len(r); x = [v[4] * 100 for v in r]; mu = sum(x) / n; byd = collections.defaultdict(list)
    for v in r: byd[v[0]].append(v[4] * 100 - mu)
    Dn = len(byd); t = mu * n / (Dn / (Dn - 1) * sum(sum(v) ** 2 for v in byd.values())) ** .5 if Dn > 1 else float("nan")
    half = used[:len(used) // 2]; h1 = [v[4] * 100 for v in r if v[0] in half]; h2 = [v[4] * 100 for v in r if v[0] not in half]
    up = sum(sum(v) > 0 for v in byd.values()); usd = [v[5] for v in r]; at100 = sum(min(100, v[5]) / v[2] * v[4] for v in r) / len(used)
    print(f"{name:<34}{n:>5}{Dn:>5}{n / len(used):>6.1f}{sum(v[2] for v in r) / n:>7.3f}{sum(v[3] for v in r) / n:>6.0%}{mu:>+8.2f}{t:>6.2f}{(S.mean(h1) if h1 else float('nan')):>+8.2f}{(S.mean(h2) if h2 else float('nan')):>+8.2f}{up:>5}/{Dn:<3}{S.median(usd):>8.0f}{sum(usd) / len(used):>9.0f}{at100:>9.2f}")
    return mu, t, (S.mean(h1) if h1 else float("nan")), (S.mean(h2) if h2 else float("nan"))
print(f"\n{'version / kind':<34}{'bets':>5}{'days':>5}{'/day':>6}{'paid':>7}{'won':>6}{'mean c':>8}{'t':>6}{'half 1':>8}{'half 2':>8}{'days>0':>9}{'med $':>8}{'$ /day':>9}{'$100/d':>9}")
res = {}
for v, title in (("outside", "OUTSIDE PRICE FAVOURS"), ("favourite", "POLYMARKET FAVOURITE (comparison)")):
    res[v] = line(title, bets[v])
    for k in sorted(nmk): line("  " + k, [x for x in bets[v] if x[1] == k])
o, f = res["outside"], res["favourite"]; ok = bool(o and f) and o[0] > 0 and o[1] >= 3 and o[2] > 0 and o[3] > 0 and o[0] > f[0]
print("\n'med $' and '$ /day' are the dollars of the fills used; '$100/d' is profit in dollars a day at $100 a market (or the fill's dollars if smaller). t is clustered by trading day.")
print(f"VERDICT by the plan's pass mark (mean > 0, t >= 3, both halves > 0, above the comparison): {'PASS' if ok else 'FAIL'}")
json.dump(bets, open(OUT + "/bets.json", "w"))
