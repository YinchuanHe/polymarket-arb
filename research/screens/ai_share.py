"""Screen 27: weekly AI-lab ranking markets against the public ranking they resolve on. Usage: ai_share.py OUTDIR
Series: openrouter-ai-market-share (#1/#2/#3 lab by share of text requests, openrouter.ai/rankings) and best-ai-model (arena.ai text #1)."""
import sys, os, re, json, time, collections, datetime as dt, requests
OUT = sys.argv[1]; os.makedirs(OUT + "/hist", exist_ok=True); os.makedirs(OUT + "/trades", exist_ok=True)
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
G, C, D = "https://gamma-api.polymarket.com", "https://clob.polymarket.com", "https://data-api.polymarket.com/v2"
OR = "https://openrouter.ai/api/frontend/v1/public/stats/rankings/author-market-share"
SERIES = ("openrouter-ai-market-share", "best-ai-model"); DAYS = (5, 3, 2, 1, 0.25)
def get(url, params, cache=None):
    if cache and os.path.exists(cache): return json.load(open(cache))
    for a in range(4):
        try:
            r = s.get(url, params=params, timeout=60)
            if r.status_code == 200:
                if cache: open(cache, "w").write(r.text)
                time.sleep(0.12); return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None
norm = lambda x: re.sub("[^a-z0-9]", "", x.lower())
ts = lambda x: dt.datetime.fromisoformat(x.replace("Z", "+00:00")).timestamp()
won = lambda m: json.loads(m["outcomePrices"])[0] == "1"
fee = lambda m, p: ((m.get("feeSchedule") or {}).get("rate") or 0) * p * (1 - p) if m.get("feesEnabled") else 0
# 1. the markets
ev = []
for closed in ("true", "false"):
    while True:
        page = get(G + "/events", {"tag_slug": "ai-rankings", "closed": closed, "limit": 100, "offset": sum(str(e["closed"]).lower() == closed for e in ev)}) or []
        ev += page
        if len(page) < 100: break
ev = [e for e in ev if e.get("seriesSlug") in SERIES]; json.dump(ev, open(OUT + "/events.json", "w"))
# 2. the ranking: weekly share of text requests by lab, 53 weeks, current week partial; "others"/"stealth" are skipped by the rules
orw = get(OR, {"modality": "text", "metric": "requests"})["data"]["data"]; json.dump(orw, open(OUT + "/openrouter_weekly.json", "w"))
rank = {w["x"]: [norm(k) for k, v in sorted(w["ys"].items(), key=lambda kv: -kv[1]) if norm(k) not in ("others", "stealth")] for w in orw}
share = {w["x"]: {norm(k): v / sum(w["ys"].values()) for k, v in w["ys"].items()} for w in orw}
weeks = sorted(rank); done = weeks[:-1]
print("OpenRouter weekly history:", weeks[0], "to", weeks[-1], "(last is the running week)")
for k in range(3):
    same = sum(rank[a][k] == rank[b][k] for a, b in zip(done, done[1:]))
    print(f"  rank {k+1} lab same as the week before: {same}/{len(done)-1} weeks; last 13: {sum(rank[a][k] == rank[b][k] for a, b in zip(done[-14:], done[-13:]))}/13")
# 3. resolved weeks: what the winner, the market favourite and last week's holder of the rank cost N days before the end
def price(m, t, T):   # hourly history; interval=max only reaches back a month, an explicit window of 9 days works for older markets
    h = (get(C + "/prices-history", {"market": json.loads(m["clobTokenIds"])[0], "startTs": int(T - 8 * 86400), "endTs": int(T + 86400), "fidelity": 60}, f"{OUT}/hist/{m['id']}.json") or {}).get("history", [])
    p = [x["p"] for x in h if x["t"] <= t]
    return p[-1] if p else None
rows = []
for e in sorted(ev, key=lambda e: e["endDate"]):
    if not e["closed"]: continue
    ms = [m for m in e["markets"] if (m.get("volumeNum") or 0) > 0]; win = [m for m in ms if won(m)]
    if len(win) != 1: continue
    r = {"series": e["seriesSlug"], "title": e["title"], "vol": e["volume"], "winner": win[0]["groupItemTitle"]}
    if e["seriesSlug"] == SERIES[0]:   # measured week Monday..Sunday UTC; T = end of that week, a few hours before resolution
        d = dt.datetime.strptime(re.search(r"week of (\w+ \d+)", e["title"]).group(1) + " " + e["endDate"][:4], "%B %d %Y").replace(tzinfo=dt.timezone.utc)
        k = int(re.search(r"#(\d)", e["title"]).group(1)) - 1; wk = d.strftime("%Y-%m-%d"); T = d.timestamp() + 7 * 86400
        prev = weeks[weeks.index(wk) - 1]; r.update(week=wk, k=k + 1, source_winner=rank[wk][k], prior=rank[prev][k], margin=share[wk][rank[wk][k]] - share[wk][rank[wk][k + 1]])
    else: T = ts(e["closedTime"])     # checked 12:00 ET on the day; closedTime is about two hours later
    for n in DAYS:
        px = {m["groupItemTitle"]: (price(m, T - n * 86400, T), m) for m in ms}; px = {a: v for a, v in px.items() if v[0] is not None}
        if not px: continue
        fav = max(px, key=lambda a: px[a][0]); p, m = px[fav]
        r[n] = {"win_p": px.get(r["winner"], (None,))[0], "fav": fav, "fav_p": p, "fav_cost": p + fee(m, p), "fav_won": fav == r["winner"]}
        pr = [a for a in px if norm(a) == r.get("prior")]
        if pr: r[n].update(prior_p=px[pr[0]][0], prior_cost=px[pr[0]][0] + fee(px[pr[0]][1], px[pr[0]][0]), prior_won=pr[0] == r["winner"])
    rows.append(r)
json.dump(rows, open(OUT + "/resolved.json", "w"), indent=1)
for sl in SERIES:
    R = [r for r in rows if r["series"] == sl]; wk = len({r.get("week", r["title"]) for r in R})
    print(f"\n{sl}: {len(R)} resolved events in {wk} weeks, ${sum(r['vol'] for r in R)/wk:,.0f} traded per week, last 8 weeks ${sum(r['vol'] for r in R[-(len(R)//wk)*8:])/8:,.0f}")
    if sl == SERIES[0]: print("  resolution matches my reading of the source:", sum(norm(r["winner"]) == r["source_winner"] for r in R), "/", len(R))
    for n in DAYS:
        X = [r[n] for r in R if n in r and r[n]["win_p"] is not None]
        if not X: continue
        line = f"  {n:>4}d before: n={len(X)} winner cost {100*sum(x['win_p'] for x in X)/len(X):.1f}c; favourite won {sum(x['fav_won'] for x in X)}/{len(X)} at avg {100*sum(x['fav_p'] for x in X)/len(X):.1f}c, P&L after fee {100*sum(x['fav_won']-x['fav_cost'] for x in X)/len(X):+.2f}c/share"
        P = [x for x in X if "prior_p" in x]
        if P: line += f"; last week's holder won {sum(x['prior_won'] for x in P)}/{len(P)} at avg {100*sum(x['prior_p'] for x in P)/len(P):.1f}c, P&L {100*sum(x['prior_won']-x['prior_cost'] for x in P)/len(P):+.2f}c"
        cheap = [x for x in X if x["fav_p"] < 0.9]
        print(line + f"; favourite under 90c: {len(cheap)} (won {sum(x['fav_won'] for x in cheap)}, P&L {100*sum(x['fav_won']-x['fav_cost'] for x in cheap):+.0f}c total)")
# 4. who trades: taker fills of the last 4 OpenRouter weeks, by price band and wallet
tr = []
for e in [e for e in sorted(ev, key=lambda e: e["endDate"]) if e["closed"] and e["seriesSlug"] == SERIES[0]][-12:]:
    for m in e["markets"]:
        if not (m.get("volumeNum") or 0): continue
        j = get(D + "/trades", {"condition": m["conditionId"], "limit": 1000}, f"{OUT}/trades/{m['id']}.json") or {"data": []}
        tr += [{"w": x["proxy_wallet"], "usd": x["size"] * x["price"], "yes_p": x["price"] if x.get("outcome_index", 0) == 0 else 1 - x["price"], "buy_yes": (x["side"] == "BUY") == (x.get("outcome_index", 0) == 0), "won": won(m), "t": x["timestamp"], "e": e["title"]} for x in j["data"]]
if tr:
    usd = sum(x["usd"] for x in tr); live = [x for x in tr if 0.05 < x["yes_p"] < 0.95]; by = collections.Counter()
    for x in tr: by[x["w"]] += x["usd"]
    print(f"\ntaker fills, last 4 OpenRouter weeks: {len(tr)} fills ${usd:,.0f} cash, {len(by)} wallets, top 5 wallets {100*sum(v for _, v in by.most_common(5))/usd:.0f}% of cash")
    print(f"  cash at a YES price between 5c and 95c: ${sum(x['usd'] for x in live):,.0f} ({100*sum(x['usd'] for x in live)/usd:.0f}%), {len({x['w'] for x in live})} wallets; rest is buying near-certain sides")
    wb = [x for x in live if x["won"] and x["buy_yes"]]; lb = [x for x in live if not x["won"] and x["buy_yes"]]
    print(f"  in that band: takers buying the eventual winner ${sum(x['usd'] for x in wb):,.0f} at avg {100*sum(x['usd'] for x in wb)/max(1e-9, sum(x['usd']/x['yes_p'] for x in wb)):.0f}c; buying an eventual loser ${sum(x['usd'] for x in lb):,.0f}")
    json.dump(tr, open(OUT + "/taker_fills.json", "w"))
# 5. live books against the running week
print("\nlive books; running OpenRouter week", weeks[-1], "so far:", ", ".join(f"{a} {100*share[weeks[-1]][a]:.1f}%" for a in rank[weeks[-1]][:5]))
live = []
for e in [e for e in ev if not e["closed"]]:
    for m in e["markets"]:
        if m.get("closed") or not m.get("bestAsk") or m["bestAsk"] >= 1: continue
        b = get(C + "/book", {"token_id": json.loads(m["clobTokenIds"])[0]}) or {}
        asks = sorted(((float(a["price"]), float(a["size"])) for a in b.get("asks", [])), key=lambda a: a[0]); bids = sorted(((float(a["price"]), float(a["size"])) for a in b.get("bids", [])), key=lambda a: -a[0])
        if not asks or not bids or bids[0][0] < 0.03: continue
        live.append({"event": e["title"], "outcome": m["groupItemTitle"], "bid": bids[0][0], "ask": asks[0][0], "ask_usd": asks[0][0] * asks[0][1], "fee": fee(m, asks[0][0]), "vol": m.get("volumeNum")})
        print(f"  {e['title'][:44]:44} {m['groupItemTitle'][:22]:22} bid {bids[0][0]:.3f} ask {asks[0][0]:.3f} spread {100*(asks[0][0]-bids[0][0]):.1f}c  ${asks[0][0]*asks[0][1]:,.0f} at ask  fee {100*fee(m, asks[0][0]):.2f}c")
json.dump(live, open(OUT + "/live_books.json", "w"), indent=1)
