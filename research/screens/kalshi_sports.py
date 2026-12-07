"""Screen: before a game starts, how far apart are Polymarket and Kalshi on the same winner? Usage: kalshi_sports.py OUTDIR"""
import sys, json, time, calendar, requests
from concurrent.futures import ThreadPoolExecutor
OUT = sys.argv[1]; K = "https://api.elections.kalshi.com/trade-api/v2"; G = "https://gamma-api.polymarket.com"
MON = dict(zip("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), range(1, 13)))
def get(url, params=None):
    for a in range(5):
        try:
            r = requests.get(url, params=params, headers={"User-Agent": "pmarb-scanner/0.1"}, timeout=40)
            if r.status_code == 200: return r.json()
            if r.status_code == 404: return None
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None
ts = lambda s: calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
games = {}
for series, league in (("KXNBAGAME", "nba"), ("KXNFLGAME", "nfl"), ("KXNHLGAME", "nhl")):
    cursor = None
    for _ in range(6):
        j = get(K + "/markets", {"series_ticker": series, "status": "settled", "limit": 1000, **({"cursor": cursor} if cursor else {})}) or {}
        for m in j.get("markets") or []:
            code = m["event_ticker"].split("-")[1]; team = m["ticker"].split("-")[-1]
            g = games.setdefault(m["event_ticker"], {"league": league, "series": series, "date": f"20{code[:2]}-{MON[code[2:5]]:02d}-{code[5:7]}", "pair": code[7:], "sides": {}})
            g["sides"][team] = {"ticker": m["ticker"], "won": m.get("result") == "yes", "volume": float(m.get("volume_fp") or 0)}
        cursor = j.get("cursor")
        if not cursor or not j.get("markets"): break
print("kalshi games", len(games), flush=True)
def one(item):
    ev, g = item
    teams = [t for t in g["sides"] if t != "TIE"]
    if len(teams) != 2: return None
    a = teams[0] if g["pair"].startswith(teams[0]) else teams[1]; b = teams[1] if a == teams[0] else teams[0]
    e = None
    for x, y in ((a, b), (b, a)):
        r = get(G + "/events", {"slug": f"{g['league']}-{x.lower()}-{y.lower()}-{g['date']}"})
        if r: e = r[0]; break
    if not e: return {"ev": ev, "miss": "no polymarket event"}
    m = next((m for m in e.get("markets") or [] if m.get("sportsMarketType") == "moneyline"), None)
    if not m or not m.get("gameStartTime"): return {"ev": ev, "miss": "no moneyline"}
    start = ts(m["gameStartTime"].replace(" ", "T")); toks = json.loads(m["clobTokenIds"]); names = json.loads(m["outcomes"])
    h = (get("https://clob.polymarket.com/prices-history", {"market": toks[0], "startTs": start - 4 * 3600, "endTs": start + 60, "fidelity": 1}) or {}).get("history") or []
    # which Kalshi side is Polymarket's first outcome: the event slug puts the teams in the same order as the outcomes
    first = e["slug"].split("-")[1].upper(); side = g["sides"].get(first)
    if not side: return {"ev": ev, "miss": "team codes differ"}
    c = (get(K + f"/series/{g['series']}/markets/{side['ticker']}/candlesticks", {"start_ts": start - 4 * 3600, "end_ts": start + 60, "period_interval": 1}) or {}).get("candlesticks") or []
    out = {"ev": ev, "league": g["league"], "start": start, "team": names[0], "won": side["won"], "kalshi_volume": side["volume"], "pm_volume": float(m.get("volumeNum") or 0), "fee": float((m.get("feeSchedule") or {}).get("rate") or 0), "at": {}}
    for mins in (180, 60, 10):
        t = start - mins * 60; p = [x for x in h if x["t"] <= t]; k = [x for x in c if x["end_period_ts"] <= t and x.get("yes_bid", {}).get("close_dollars") and x.get("yes_ask", {}).get("close_dollars")]
        if p and k and t - p[-1]["t"] <= 1800 and t - k[-1]["end_period_ts"] <= 1800:
            out["at"][mins] = {"pm": p[-1]["p"], "kbid": float(k[-1]["yes_bid"]["close_dollars"]), "kask": float(k[-1]["yes_ask"]["close_dollars"])}
    return out
with ThreadPoolExecutor(8) as ex: rows = [r for r in ex.map(one, games.items()) if r]
json.dump(rows, open(OUT + "/kalshi_sports.json", "w")); print("matched", sum("at" in r for r in rows), "missed", sum("miss" in r for r in rows))
