"""Screen (idea 59): what did the makers who were filled on the hourly Bitcoin and Ether strike ladders make or lose?
Reads public Gamma /events (series bitcoin-multi-strikes-hourly and ethereum-multi-strikes-hourly: "Bitcoin above ___ on
December 15, 8PM ET?", settled on the close of the Binance one-hour candle), the Data API /v2/trades (taker fills), the
CLOB /books (live books) and Coinbase one-minute candles (api.exchange.coinbase.com; api.binance.com refuses this
location). Read requests only. Wallets are turned into running numbers at the pull and never written.

  hourly_ladder_makers.py OUTDIR pull [DAYS=14]   settled events, their taker fills and the candles -> events.json, tape.jsonl, spot.json
  hourly_ladder_makers.py OUTDIR report           the numbers -> report.txt
  hourly_ladder_makers.py OUTDIR book             the live books of the open hours, four strikes nearest the spot price -> book.txt (appended)

A fill: the taker bought or sold one token at price p; the maker took the other side at p; the taker paid the fee
rate x p x (1 - p) a share. Maker result at settlement = (p - payoff) for a token the maker sold, (payoff - p) for one
it bought. Maker result against fair value = the same with payoff replaced by a normal-distribution fair value:
P(close > strike) = Phi(ln(S / K) / (sigma x sqrt(minutes left))), S = the Coinbase USD price at the open of the minute of
the fill times the day's median USDT/USD ratio, sigma = the standard deviation of the 60 one-minute returns before it.
t-statistics are on dollars a cluster, a cluster being one settlement hour (both coins together).
"""
import collections, datetime as dt, json, math, statistics, sys, time
from concurrent.futures import ThreadPoolExecutor
import requests

OUT, MODE = sys.argv[1], sys.argv[2]
G, DATA, CLOB, CB = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com/v2", "https://clob.polymarket.com", "https://api.exchange.coinbase.com"
SERIES = {"BTC": "bitcoin-multi-strikes-hourly", "ETH": "ethereum-multi-strikes-hourly"}
ENGINE = dt.datetime(2026, 12, 14, 8, 8, tzinfo=dt.timezone.utc).timestamp()
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"


def get(url, params=None):
    for a in range(5):
        try:
            r = s.get(url, params=params, timeout=60)
            if r.status_code == 200: return r.json()
            if r.status_code in (400, 404): return None
        except requests.RequestException: pass
        time.sleep(1 + 2 * a)
    return None
def ts(x): return dt.datetime.fromisoformat(x.replace("Z", "+00:00")).timestamp()
def iso(t): return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def events(coin, lo, hi, closed):
    out = []
    while True:
        page = get(G + "/events", {"series_slug": SERIES[coin], "limit": 100, "offset": len(out), "end_date_min": iso(lo), "end_date_max": iso(hi),
                                   "order": "endDate", "ascending": "true", "closed": closed}) or []
        out += page
        if len(page) < 100: return out
def slim(coin, e):
    ms = []
    for m in e["markets"]:
        try: strike = float(m["groupItemTitle"].replace(",", "").replace("$", ""))
        except (KeyError, ValueError): continue
        prices = json.loads(m.get("outcomePrices") or "[]")
        ms.append({"condition": m["conditionId"], "strike": strike, "tokens": json.loads(m["clobTokenIds"]), "yes_won": prices[0] == "1" if prices and set(prices) == {"0", "1"} else None,
                   "fee": (m.get("feeSchedule") or {}).get("rate", 0) if m.get("feesEnabled") else 0, "rewards": bool(m.get("clobRewards"))})
    return {"coin": coin, "slug": e["slug"], "end": ts(e["endDate"]), "start": ts(e["startDate"]), "markets": ms}


if MODE == "pull":
    days = int(sys.argv[3]) if len(sys.argv) > 3 else 14
    now = time.time(); evs = [slim(c, e) for c in SERIES for e in events(c, now - days * 86400, now, "true")]
    json.dump(evs, open(f"{OUT}/events.json", "w")); print("settled events", len(evs), flush=True)
    def fills(e):
        by, out, cursor = {m["condition"]: m for m in e["markets"]}, [], None
        while True:
            j = get(DATA + "/trades", {"condition": ",".join(by), "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})}) or {}
            d = j.get("data") or []; out += [x for x in d if x["condition_id"] in by]
            cursor = (j.get("pagination") or {}).get("next_cursor")
            if not d or not cursor: return e, out
    takers = {}
    with ThreadPoolExecutor(6) as ex, open(f"{OUT}/tape.jsonl", "w") as f:
        for e, out in ex.map(fills, evs):       # time, event, condition, token index, taker bought, price, shares, taker number
            for x in out:
                f.write(json.dumps([x["timestamp"], e["slug"], x["condition_id"], x["outcome_index"], x["side"] == "BUY", x["price"], x["size"],
                                    takers.setdefault(x["proxy_wallet"], len(takers))]) + "\n")
    lo = min(e["start"] for e in evs) - 7200; spot = {}
    for coin in SERIES:
        for quote in ("USD", "USDT"):
            rows, t = {}, lo
            while t < now:
                for c in get(f"{CB}/products/{coin}-{quote}/candles", {"granularity": 60, "start": iso(t), "end": iso(t + 300 * 60)}) or []: rows[c[0]] = (c[3], c[4], c[5])
                t += 300 * 60
            spot[f"{coin}-{quote}"] = sorted((k, *v) for k, v in rows.items()); print(coin, quote, "minutes", len(rows), flush=True)
    json.dump(spot, open(f"{OUT}/spot.json", "w"))

elif MODE == "report":
    evs = {e["slug"]: e for e in json.load(open(f"{OUT}/events.json"))}
    tape = [json.loads(l) for l in open(f"{OUT}/tape.jsonl")]; spot = json.load(open(f"{OUT}/spot.json")); lines = []
    def say(*a): lines.append(" ".join(str(x) for x in a)); print(lines[-1])
    usd, ratio = {}, {}
    for coin in SERIES:
        usd[coin] = {r[0]: (r[1], r[2]) for r in spot[f"{coin}-USD"]}; per = collections.defaultdict(list)
        for t, o, c, v in spot[f"{coin}-USDT"]:
            if v > 0 and t in usd[coin]: per[t // 86400].append(c / usd[coin][t][1])
        ratio[coin] = {d: statistics.median(v) for d, v in per.items()}
        say(coin, "Coinbase USD minutes", len(usd[coin]), "| USDT/USD median ratio by day: lowest", round(min(ratio[coin].values()), 5), "highest", round(max(ratio[coin].values()), 5))
    def fair(coin, t, strike, end):
        """P(close > strike) from the price at the open of the minute of the fill and the last hour's one-minute returns; also the distance in standard deviations."""
        m = int(t) // 60 * 60; px = usd[coin]
        if m not in px or end - t <= 0: return None, None
        closes = [px[m - 60 * k][1] for k in range(1, 62) if m - 60 * k in px]
        if len(closes) < 40: return None, None
        sd = statistics.pstdev(math.log(a / b) for a, b in zip(closes, closes[1:])) * math.sqrt((end - t) / 60)
        z = math.log(px[m][0] * ratio[coin].get(m // 86400, 1) / strike) / max(sd, 1e-9)
        return 0.5 * (1 + math.erf(z / math.sqrt(2))), abs(z)
    rows = []
    for t, slug, cond, idx, buy, p, size, who in tape:
        e = evs[slug]; m = next(x for x in e["markets"] if x["condition"] == cond)
        if m["yes_won"] is None: continue
        payoff = 1.0 if (idx == 0) == m["yes_won"] else 0.0
        fv, z = fair(e["coin"], t, m["strike"], e["end"])
        if fv is not None and idx == 1: fv = 1 - fv
        sign = 1 if buy else -1                              # the maker sold when the taker bought
        rows.append({"t": t, "coin": e["coin"], "end": e["end"], "left": e["end"] - t, "p": p, "size": size, "usd": p * size, "who": who, "z": z, "buy": buy,
                     "settle": sign * (p - payoff) * size, "fair": None if fv is None else sign * (p - fv) * size, "fee": m["fee"] * p * (1 - p) * size})
    def line(name, rs):
        """Taker dollars, makers' result at settlement and against fair value in dollars and cents a share, t clustered by settlement hour."""
        if not rs: return say(f"  {name:28s} no fills")
        def tstat(key):
            per = collections.defaultdict(float)
            for r in rs:
                if r[key] is not None: per[r["end"]] += r[key]
            v = list(per.values())
            return sum(v) / (statistics.stdev(v) * math.sqrt(len(v))) if len(v) > 2 and statistics.stdev(v) > 0 else float("nan")
        sh, got, fr = sum(r["size"] for r in rs), sum(r["settle"] for r in rs), [r for r in rs if r["fair"] is not None]
        fsh, fgot = sum(r["size"] for r in fr), sum(r["fair"] for r in fr)
        say(f"  {name:28s} fills {len(rs):6d} hours {len({r['end'] for r in rs}):4d} takers {len({r['who'] for r in rs}):4d} | taker ${sum(r['usd'] for r in rs):10,.0f} shares {sh:10,.0f} fee ${sum(r['fee'] for r in rs):7,.0f}"
            f" | makers at settlement ${got:+9,.0f} = {100 * got / sh:+6.2f}c a share (t {tstat('settle'):+.2f}) | against fair value ${fgot:+9,.0f} = {100 * fgot / max(fsh, 1):+6.2f}c a share (t {tstat('fair'):+.2f}, {len(fr)} fills)")
    span = (max(r["end"] for r in rows) - min(r["end"] for r in rows)) / 86400 + 1 / 24
    say(f"settled events {len(evs)}, with a fill {len({(r['coin'], r['end']) for r in rows})}; fills {len(rows)}; hours {iso(min(r['end'] for r in rows))} to {iso(max(r['end'] for r in rows))} ({span:.1f} days)")
    for coin in SERIES:
        d = sum(r["usd"] for r in rows if r["coin"] == coin)
        say(f"{coin}: taker ${d:,.0f} = ${d / span:,.0f} a day, ${d / span / 24:,.0f} an hour; shares {sum(r['size'] for r in rows if r['coin'] == coin) / span:,.0f} a day")
    mid = lambda r: 0.05 <= r["p"] <= 0.95
    say("\nALL FILLS (the mark against fair value has no fills after the hour's end and none without candles)")
    line("all", rows); line("BTC", [r for r in rows if r["coin"] == "BTC"]); line("ETH", [r for r in rows if r["coin"] == "ETH"])
    line("old engine", [r for r in rows if r["t"] < ENGINE]); line("new engine", [r for r in rows if r["t"] >= ENGINE])
    line("price 5c-95c", [r for r in rows if mid(r)]); line("price under 5c or over 95c", [r for r in rows if not mid(r)])
    line("taker bought", [r for r in rows if r["buy"]]); line("taker sold", [r for r in rows if not r["buy"]])
    say("\nBY TIME LEFT TO THE HOUR'S END (minutes)")
    for lo, hi in ((60, 1e9), (30, 60), (10, 30), (2, 10), (0, 2), (-1e9, 0)):
        line(f"{lo if lo > -1e8 else 'after':>5} to {hi if hi < 1e8 else 'open':>4}", [r for r in rows if lo * 60 < r["left"] <= hi * 60])
    say("\nBY DISTANCE FROM THE MONEY (standard deviations of the price move left; fills before the end with candles)")
    for lo, hi in ((0, 0.5), (0.5, 1), (1, 2), (2, 1e9)):
        line(f"{lo} to {hi if hi < 1e8 else 'more'} sd", [r for r in rows if r["z"] is not None and lo <= r["z"] < hi])
    say("\nBY PRICE OF THE TOKEN TRADED")
    for lo, hi in ((0, 0.05), (0.05, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 0.95), (0.95, 1.01)):
        line(f"{lo:.2f} to {hi:.2f}", [r for r in rows if lo <= r["p"] < hi])
    say("\nNEAR THE MONEY (under 1 sd) BY TIME LEFT")
    for lo, hi in ((60, 1e9), (30, 60), (10, 30), (0, 10)):
        line(f"{lo:>5} to {hi if hi < 1e8 else 'open':>4}", [r for r in rows if r["z"] is not None and r["z"] < 1 and lo * 60 < r["left"] <= hi * 60])
    say("\nSINGLE HOURS AND TAKERS")
    per, by_who = collections.defaultdict(lambda: [0.0, 0.0]), collections.defaultdict(lambda: [0.0, 0.0])
    for r in rows:
        per[(r["coin"], r["end"])][0] += r["usd"]; per[(r["coin"], r["end"])][1] += r["settle"]
        by_who[r["who"]][0] += r["usd"]; by_who[r["who"]][1] += r["settle"]
    tot, got = sum(v[0] for v in per.values()), sum(v[1] for v in per.values())
    big, worst, best = max(per.items(), key=lambda x: x[1][0]), min(per.items(), key=lambda x: x[1][1]), max(per.items(), key=lambda x: x[1][1])
    say(f"  largest hour by taker dollars: {big[0][0]} {iso(big[0][1])} ${big[1][0]:,.0f} = {big[1][0] / tot:.1%} of the dollars; makers there ${big[1][1]:+,.0f}")
    say(f"  makers' worst hour {worst[0][0]} {iso(worst[0][1])} ${worst[1][1]:+,.0f}; best hour {best[0][0]} {iso(best[0][1])} ${best[1][1]:+,.0f}; total ${got:+,.0f}; "
        f"hours with makers ahead {sum(v[1] > 0 for v in per.values())} of {len(per)}")
    top = sorted(by_who.values(), key=lambda v: -v[0])
    say(f"  takers {len(top)}; the largest gave {top[0][0] / tot:.1%} of taker dollars, the largest five {sum(v[0] for v in top[:5]) / tot:.1%}; makers' result against those five ${sum(v[1] for v in top[:5]):+,.0f}, "
        f"against all the others ${sum(v[1] for v in top[5:]):+,.0f}")
    five = set(sorted(by_who, key=lambda w: -by_who[w][0])[:5])
    line("the five largest takers", [r for r in rows if r["who"] in five]); line("all other takers", [r for r in rows if r["who"] not in five])
    line("others, price 5c-95c", [r for r in rows if r["who"] not in five and mid(r)])
    say(f"  markets listed in a reward programme (clobRewards): {sum(m['rewards'] for e in evs.values() for m in e['markets'])} of {sum(len(e['markets']) for e in evs.values())}")
    open(f"{OUT}/report.txt", "w").write("\n".join(lines) + "\n")

elif MODE == "book":
    now = time.time(); lines = [f"read {iso(now)}"]
    for coin in SERIES:
        c = get(f"{CB}/products/{coin}-USD/candles", {"granularity": 60}) or [[0, 0, 0, 0, 0]]
        lines.append(f"{coin} Coinbase USD last minute close {c[0][4]}")
        for e in sorted((slim(coin, e) for e in events(coin, now - 600, now + 3 * 3600, "false")), key=lambda e: e["end"]):
            tok = {m["tokens"][0]: m for m in e["markets"]}
            books = s.post(CLOB + "/books", json=[{"token_id": t} for t in tok], timeout=60).json()
            lines.append(f"  {e['slug']}: {(e['end'] - now) / 60:.0f} minutes left, {len(tok)} strikes")
            near = sorted(sorted(books, key=lambda b: abs(tok[b["asset_id"]]["strike"] - c[0][4]))[:4], key=lambda b: tok[b["asset_id"]]["strike"])
            for b in near:                                   # the four strikes nearest the spot price
                bids, asks = sorted(((float(x["price"]), float(x["size"])) for x in b["bids"]), reverse=True), sorted((float(x["price"]), float(x["size"])) for x in b["asks"])
                if not bids or not asks: lines.append(f"    strike {tok[b['asset_id']]['strike']:>8,.0f}: one side empty"); continue
                lines.append(f"    strike {tok[b['asset_id']]['strike']:>8,.0f}: bid {bids[0][0]:.3f} x {bids[0][1]:,.0f} | ask {asks[0][0]:.3f} x {asks[0][1]:,.0f} | spread {100 * (asks[0][0] - bids[0][0]):.1f}c | "
                             f"within 5c of the best: {sum(q for p, q in bids if p >= bids[0][0] - 0.05):,.0f} bid, {sum(q for p, q in asks if p <= asks[0][0] + 0.05):,.0f} offered")
    print("\n".join(lines)); open(f"{OUT}/book.txt", "a").write("\n".join(lines) + "\n\n")
