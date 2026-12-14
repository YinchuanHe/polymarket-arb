"""Screen (idea 44): weekly Polymarket bins on "Democratic 2028 presidential odds" against the number they settle on.
Usage: odds_of_odds.py OUTDIR [drift]     (read requests only; writes odds_of_odds[_drift].json and .txt into OUTDIR)

The rules settle the bins on PredictionMarketOdds.com's hourly print for the Democratic Party in "2028 Presidential
Winner by Party" for the hour ending 12:00 ET on the Friday: a liquidity-weighted mean over several venues of each
venue's median of 60 one-minute marks, published to 0.1%. It is NOT the Polymarket price. This script reads
  - Gamma: the events of the two weekly series (bins, and up or down), their rules, fees and reward settings
  - predictionmarketodds.com/history/…jsonl: every hourly print of that index (the settlement series itself)
  - Data API /v2/prices-history: hourly midpoints of the Polymarket market inside the index, for comparison only
  - CLOB /books: the live books;  Data API /v2/trades: taker fills of the weeks already settled
Fair chance of a bin = the share of the index's own past h-hour changes (only those complete when the quote was
there) that would carry the latest published print into the bin, h = hours left to the settlement print. The mean
of those changes is removed (a price should not trend); pass "drift" to keep it and see how much the answer leans on it.
A taker fill is flagged when fair - price - fee > MARGIN for the token bought (a sale of one side is read as a buy
of the other at 1 - price). Wallets are not read."""
import sys, json, re, time, bisect, collections, datetime as dt
from zoneinfo import ZoneInfo
import requests

OUT = sys.argv[1]; DRIFT = "drift" in sys.argv[2:]; MARGIN = 0.03; PUBLISH_LAG = 120           # a print is on the site about a minute after its hour ends
G, CLOB, DATA, PMO = "https://gamma-api.polymarket.com", "https://clob.polymarket.com", "https://data-api.polymarket.com/v2", "https://predictionmarketodds.com"
SERIES = ("democratic-2028-presidential-odds", "democratic-2028-presidential-odds-up-or-down")
UNDERLYING = "which-party-wins-2028-us-presidential-election"
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"

def get(url, **params):
    for a in range(5):
        try:
            r = s.get(url, params=params, timeout=60)
            if r.status_code == 200: return r
        except Exception: pass
        time.sleep(1 + 2 * a)
    raise SystemExit(f"no answer from {url}")

def fee(p, rate): return rate * p * (1 - p)

# the index: hour-end unix time -> print
hist = [json.loads(x) for x in get(PMO + "/history/president_2028_party__democratic_party.jsonl").text.splitlines() if x.strip()]
ends = [int(dt.datetime.fromisoformat(h["window_end"].replace("Z", "+00:00")).timestamp()) for h in hist]
vals = [float(h["value"]) for h in hist]                      # no NO_PRINT hours in the file so far; the script would stop on one

def known(t):
    """Index of the latest print already published at unix time t."""
    return bisect.bisect_right(ends, t - PUBLISH_LAG) - 1

def fair(i, h, lo, hi):
    """Chance the print h hours after print i lies in [lo, hi), from the h-hour changes complete by print i."""
    if h <= 0: return float(lo <= vals[i + h] < hi)             # the settlement print itself is out
    d = [vals[k] - vals[k - h] for k in range(h, i + 1)]
    if len(d) < 200: return None
    mean = 0 if DRIFT else sum(d) / len(d)
    return sum(lo <= round(vals[i] + x - mean, 3) < hi for x in d) / len(d)

def settle_time(text, which=0):
    day = re.findall(r"12:00 PM ET on (\w+ \d+, \d{4})", text)[which]
    return int(dt.datetime.strptime(day + " 12", "%B %d, %Y %H").replace(tzinfo=ZoneInfo("America/New_York")).timestamp())

def tokens(e):
    """Every token of an event as (label, token id, lo, hi, won, market): it pays if the settlement print is in [lo, hi)."""
    out = []
    for m in e["markets"]:
        ids, won = json.loads(m["clobTokenIds"]), json.loads(m.get("outcomePrices") or "[0,0]")
        if m.get("groupItemTitle"):                             # a bin: "<64%", "64-66%", ">72%"
            a = [float(x) / 100 for x in re.findall(r"[\d.]+", m["groupItemTitle"])]
            lo, hi = (0, a[0]) if m["groupItemTitle"][0] == "<" else (a[0], 9) if m["groupItemTitle"][0] == ">" else a
            out.append((m["groupItemTitle"], ids[0], [(lo, hi)], float(won[0]), m))
            out.append(("not " + m["groupItemTitle"], ids[1], [(0, lo), (hi, 9)], float(won[1]), m))
        else:                                                   # up or down against the print one week (or as written) earlier
            ref = vals[ends.index(settle_time(m["description"], 1))]
            out.append((f"Up from {ref:.3f}", ids[0], [(ref + 0.001, 9)], float(won[0]), m))
            out.append((f"Down from {ref:.3f}", ids[1], [(0, ref + 0.001)], float(won[1]), m))
    return out

def chance(i, h, ranges):
    parts = [fair(i, h, lo, hi) for lo, hi in ranges]
    return None if None in parts else sum(parts)

events = [e for x in SERIES for c in ("true", "false") for e in get(G + "/events", series_slug=x, closed=c, limit=100).json()]
lines, result = [], {"at": time.time(), "prints": len(vals), "first_print": hist[0]["window_end"], "last_print": hist[-1]["window_end"]}
def say(x=""): lines.append(x); print(x, flush=True)

say(f"Index: {len(vals)} hourly prints {hist[0]['window_end']} to {hist[-1]['window_end']}, now {vals[-1]:.3f}")
for h in (1, 24, 48, 96, 168):
    d = sorted(abs(vals[k] - vals[k - h]) for k in range(h, len(vals)))
    say(f"  |change| over {h:>3} h: median {d[len(d) // 2]:.3f}  90th {d[int(len(d) * .9)]:.3f}  99th {d[int(len(d) * .99)]:.3f}  max {d[-1]:.3f}   ({len(d)} overlapping windows)")

# the Polymarket market inside the index, hourly midpoints (the endpoint gives 15 days a call)
u = [m for m in get(G + "/events", slug=UNDERLYING).json()[0]["markets"] if "Democrats" in m["question"]][0]
pm, now = {}, int(time.time())
for k in range(7):
    for row in get(DATA + "/prices-history", token_id=json.loads(u["clobTokenIds"])[0], start=now - 15 * 86400 * (k + 1), end=now - 15 * 86400 * k, bucket_seconds=3600, limit=5000).json()["data"]:
        pm[row["timestamp"] // 3600 * 3600] = row["price"]
both = [(vals[i], pm[t - 3600]) for i, t in enumerate(ends) if t - 3600 in pm]
d24 = [(vals[i] - vals[i - 24], pm[ends[i] - 3600] - pm[ends[i - 24] - 3600]) for i in range(24, len(ends)) if ends[i] - 3600 in pm and ends[i - 24] - 3600 in pm]
gap = sorted(a - b for a, b in both)
say(f"Polymarket's own market (bid {u.get('bestBid')}, ask {u.get('bestAsk')}) against the index over {len(both)} hours: index minus Polymarket midpoint "
    f"median {gap[len(gap) // 2]:+.3f}, 5th {gap[len(gap) // 20]:+.3f}, 95th {gap[-len(gap) // 20]:+.3f}; "
    f"24-hour changes agree in sign {sum((a > 0) == (b > 0) for a, b in d24 if a and b) / max(1, sum(1 for a, b in d24 if a and b)):.0%} of the time")

# 1. live books against the fair chance
say(); say(f"LIVE ({dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC). A buy is flagged when fair - ask - fee > {MARGIN}.")
live = [e for e in events if not e["closed"]]; result["live"] = []
SIDE = 1000 / 2 / max(1, sum(1 for e in live for m in e["markets"] if m.get("clobRewards")))      # a $1,000 account over every rewarded market, both sides
for e in live:
    T = settle_time(e["description"]); i = known(time.time()); h = round((T - ends[i]) / 3600); toks = tokens(e)
    books = {b["asset_id"]: b for b in s.post(CLOB + "/books", json=[{"token_id": t[1]} for t in toks], timeout=60).json()}
    say(f"{e['title']}  settles on the print for the hour ending {dt.datetime.fromtimestamp(T, dt.timezone.utc):%m-%d %H:%M} UTC, {h} h after the latest print ({vals[i]:.3f}); "
        f"week volume ${float(e.get('volume') or 0):,.0f}, 24 h ${float(e.get('volume24hr') or 0):,.0f}")
    say(f"  {'token':<16} {'fair':>5} {'bid':>6} {'ask':>6} {'$ at ask':>9} {'edge':>7} {'$ with edge > margin':>21}")
    for label, tok, ranges, _, m in toks:
        rate = (m.get("feeSchedule") or {}).get("rate", 0) if m.get("feesEnabled") else 0
        b = books.get(tok) or {}; asks = sorted((float(x["price"]), float(x["size"])) for x in b.get("asks") or []); bids = sorted(((float(x["price"]), float(x["size"])) for x in b.get("bids") or []), reverse=True)
        f = chance(i, h, ranges); good = sum(p * n for p, n in asks if f - p - fee(p, rate) > MARGIN)
        edge = f - asks[0][0] - fee(asks[0][0], rate) if asks else None
        say(f"  {label:<16} {f:5.3f} {bids[0][0] if bids else 0:6.3f} {asks[0][0] if asks else 0:6.3f} {asks[0][0] * asks[0][1] if asks else 0:9.0f} {edge if edge is not None else 0:+7.3f} {good:21.0f}")
        result["live"].append({"event": e["slug"], "token": label, "fair": f, "bid": bids[:1], "ask": asks[:1], "edge": edge, "usd_with_edge": good, "hours": h})
    # reward pool: dollars resting inside the band, and the score share of SIDE dollars a side placed 1 cent from the midpoint
    for m in e["markets"]:
        rate = sum(float(c.get("rewardsDailyRate") or 0) for c in m.get("clobRewards") or [])
        if not rate: continue
        b = books[json.loads(m["clobTokenIds"])[0]]; bids = [(float(x["price"]), float(x["size"])) for x in b["bids"]]; asks = [(float(x["price"]), float(x["size"])) for x in b["asks"]]
        mid, v = (max(p for p, _ in bids) + min(p for p, _ in asks)) / 2, float(m["rewardsMaxSpread"]) / 100
        score = lambda rows: sum(((v - abs(p - mid)) / v) ** 2 * n for p, n in rows if abs(p - mid) <= v)    # Polymarket's published order score
        usd_b, usd_a = sum(p * n for p, n in bids if mid - p <= v), sum((1 - p) * n for p, n in asks if p - mid <= v)
        ours = min(score([(mid - 0.01, SIDE / (mid - 0.01))]), score([(mid + 0.01, SIDE / (1 - mid - 0.01))]))
        share = ours / (ours + min(score(bids), score(asks)))
        say(f"  rewards {m.get('groupItemTitle') or 'up/down'}: ${rate:.0f} a day, min size {m['rewardsMinSize']}, band +-{v * 100:.1f}c of {mid:.3f}; resting in band: ${usd_b:,.0f} of bids, ${usd_a:,.0f} of asks (cost of the No side); "
            f"${SIDE:.0f} a side 1c from the midpoint would score at least {share:.0%} = ${share * rate:.0f} a day")
        result["live"].append({"event": e["slug"], "reward_market": m.get("groupItemTitle") or "up/down", "daily": rate, "bids_in_band": usd_b, "asks_in_band": usd_a, "share_1000": share})

# 2. settled weeks: the tape against the fair chance at the time of each taker fill
say(); say(("Drift kept. " if DRIFT else "Drift removed. ") + "SETTLED WEEKS. Taker fills, each read as a buy of one token; 'flagged' = fair - price - fee > margin when it printed.")
when = lambda left: "after the print" if left <= 0 else "last hour" if left <= 3600 else "1 to 24 h" if left <= 86400 else "1 to 3 days" if left <= 3 * 86400 else "earlier"
tot = collections.defaultdict(lambda: [0, 0.0, 0, 0.0, 0.0, 0.0, 0.0, 0.0]); result["weeks"] = []           # fills, $, flagged fills, $ flagged, P&L flagged, P&L all, $ and P&L of flagged bets on a move
for e in sorted((e for e in events if e["closed"]), key=lambda e: e["endDate"]):
    T = settle_time(e["description"]); toks = tokens(e); by = {t[1]: t for t in toks}; iT = ends.index(T)
    wins = [t[0] for t in toks if t[3] == 1 and not t[0].startswith("not ")]
    model = [t[0] for t in toks if not t[0].startswith("not ") and chance(iT, 0, t[2]) == 1]
    trades, cursor = [], None
    while True:
        j = get(DATA + "/trades", condition=",".join(m["conditionId"] for m in e["markets"]), limit=500, takerOnly="true", **({"cursor": cursor} if cursor else {})).json()
        trades += j["data"]; cursor = j["pagination"].get("next_cursor")
        if not cursor or not j["data"]: break
    week = collections.defaultdict(lambda: [0, 0.0, 0, 0.0, 0.0, 0.0, 0.0, 0.0]); low = {}
    for t in trades:
        m = by[t["token_id"]][4]; rate = (m.get("feeSchedule") or {}).get("rate", 0) if m.get("feesEnabled") else 0
        tok = t["token_id"] if t["side"] == "BUY" else next(x[1] for x in toks if x[4] is m and x[1] != t["token_id"])
        p = t["price"] if t["side"] == "BUY" else 1 - t["price"]
        label, _, ranges, won, _ = by[tok]; i = known(t["timestamp"]); f = chance(i, iT - i, ranges)
        pnl = (won - p - fee(p, rate)) * t["size"]; k = when(T + PUBLISH_LAG - t["timestamp"])
        for row in (week[k], tot[k]):
            row[0] += 1; row[1] += p * t["size"]; row[5] += pnl
            if f is not None and f - p - fee(p, rate) > MARGIN:
                row[2] += 1; row[3] += p * t["size"]; row[4] += pnl
                if not any(lo <= vals[i] < hi for lo, hi in ranges): row[6] += p * t["size"]; row[7] += pnl   # pays only if the index leaves where it is
        if won == 1 and not label.startswith("not ") and p < 0.90: low[k] = low.get(k, 0) + p * t["size"]
    say(f"{e['slug'][-28:]:<28} print {vals[iT]:.3f} -> {wins} (index says {model}); a day before {vals[iT - 24]:.3f}, an hour before {vals[iT - 1]:.3f}; {len(trades)} taker fills ${sum(r[1] for r in week.values()):,.0f}")
    for k in ("earlier", "1 to 3 days", "1 to 24 h", "last hour", "after the print"):
        r = week.get(k)
        if r: say(f"    {k:<16} {r[0]:>4} fills ${r[1]:>8,.0f}   flagged {r[2]:>3} fills ${r[3]:>7,.0f} P&L ${r[4]:>+8,.0f}   winner's Yes bought below 0.90: ${low.get(k, 0):,.0f}")
    result["weeks"].append({"slug": e["slug"], "print": vals[iT], "wins": wins, "index_bin": model, "by_time": {k: v for k, v in week.items()}, "winner_below_090": low})
say("ALL SETTLED WEEKS")
for k in ("earlier", "1 to 3 days", "1 to 24 h", "last hour", "after the print"):
    r = tot[k]; say(f"    {k:<16} {r[0]:>4} fills ${r[1]:>8,.0f} (P&L of all takers ${r[5]:>+7,.0f})   flagged {r[2]:>3} fills ${r[3]:>7,.0f} P&L ${r[4]:>+8,.0f}" + (f" = {r[4] / r[3]:+.1%} of stake; of which bets on a move ${r[6]:,.0f} P&L ${r[7]:+,.0f}" if r[3] else ""))
result["total"] = dict(tot)
json.dump(result, open(OUT + f"/odds_of_odds{'_drift' * DRIFT}.json", "w"), indent=1)
open(OUT + f"/odds_of_odds{'_drift' * DRIFT}.txt", "w").write("\n".join(lines) + "\n")
