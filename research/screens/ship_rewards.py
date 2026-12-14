"""Screen (idea 46): quoting the weekly ship-count books for their maker reward pool.
Usage: ship_rewards.py OUTDIR [WEEKS]    (read requests only; WEEKS = settled weeks a series for the tape, default 3;
                                          writes ship_rewards.json and ship_rewards.txt into OUTDIR)

Reads
  - Gamma: the open and the last settled events of the five weekly series (reward rate, min size, max spread, outcomes)
  - CLOB POST /books: one snapshot of each open market's Yes book (a snapshot, not an average: say when it was taken)
  - Data API /v2/trades with and without takerOnly: a fill that is not a taker fill is a resting (maker) fill
Share of the pool: Polymarket scores a resting order ((v - s) / v)^2 x shares, v = max spread, s = distance from the
midpoint, orders under the min size score nothing, and a maker's score is the smaller of his two sides. The others'
score is taken as the smaller of the book's two sides, which is the most it can be, so our share is a floor for this
snapshot. Ours: $50 a side in a market, at 1 cent and at half the band from the midpoint; a $1,000 account can
hold ten such markets, so its figure is the ten markets that pay most. An empty band shows as a 100% share.
Makers' result on settled weeks: each resting fill held to settlement, before rewards and rebates.
Wallets are counted, never written."""
import sys, json, time, collections, datetime as dt
import requests

OUT = sys.argv[1]; WEEKS = int(sys.argv[2]) if len(sys.argv) > 2 else 3; ACCOUNT, SIDE = 1000, 50
G, CLOB, DATA = "https://gamma-api.polymarket.com", "https://clob.polymarket.com", "https://data-api.polymarket.com/v2"
SERIES = ("ships-transit-the-strait-of-hormuz", "weekly-total-bab-el-mandeb-strait", "weekly-total-suez-canal", "weekly-total-panama-canal", "weekly-total-malacca-strait")
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"

def get(url, **params):
    for a in range(5):
        try:
            r = s.get(url, params=params, timeout=90)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    raise SystemExit(f"no answer from {url}")

lines = []
def say(x=""): lines.append(x); print(x, flush=True)
def rate_of(m): return sum(float(c.get("rewardsDailyRate") or 0) for c in m.get("clobRewards") or [])
def score(rows, mid, v, least): return sum(((v - abs(p - mid)) / v) ** 2 * n for p, n in rows if abs(p - mid) <= v and n >= least)

events = {x: sorted((e for c in ("true", "false") for e in get(G + "/events", series_slug=x, closed=c, limit=100)), key=lambda e: e["endDate"]) for x in SERIES}
now = dt.datetime.now(dt.timezone.utc)

# 1. the pool and who already rests inside the band
paid = [(x, e, m) for x in SERIES for e in events[x] if not e["closed"] for m in e["markets"] if rate_of(m) and m.get("acceptingOrders")]
books = {}
for k in range(0, len(paid), 50):
    for b in s.post(CLOB + "/books", json=[{"token_id": json.loads(m["clobTokenIds"])[0]} for _, _, m in paid[k:k + 50]], timeout=60).json(): books[b["asset_id"]] = b
side, HOLD = SIDE, ACCOUNT // (2 * SIDE)
say(f"Books read {now:%Y-%m-%d %H:%M} UTC. {len(paid)} rewarded markets, pool ${sum(rate_of(m) for _, _, m in paid):,.0f} a day. Ours: ${side} a side, so ${ACCOUNT} holds {HOLD} markets.")
say(f"{'market':<44} {'$/day':>5} {'min':>4} {'band':>5} {'bid':>6} {'ask':>6} {'$bids in band':>13} {'$asks in band':>13} {'share@1c':>8} {'share@half':>10} {'$/day@1c':>8} {'$/day@half':>10}")
result, total = {"at": now.isoformat(), "markets": []}, collections.defaultdict(lambda: [0, 0.0, 0.0, 0.0, 0.0, 0.0])
for x, e, m in paid:
    over = e["endDate"] < now.isoformat()                         # the counted week has ended; the count is not yet published
    b = books.get(json.loads(m["clobTokenIds"])[0]) or {}; v, least, rate = float(m["rewardsMaxSpread"]) / 100, float(m["rewardsMinSize"]), rate_of(m)
    bids = [(float(r["price"]), float(r["size"])) for r in b.get("bids") or []]; asks = [(float(r["price"]), float(r["size"])) for r in b.get("asks") or []]
    row = {"series": x, "event": e["slug"], "rung": m["groupItemTitle"], "rate": rate, "min": least, "band": v, "week_over": over}
    if bids and asks:
        bb, ba = max(p for p, _ in bids), min(p for p, _ in asks); mid = (bb + ba) / 2
        usd_b = sum(p * n for p, n in bids if mid - p <= v); usd_a = sum((1 - p) * n for p, n in asks if p - mid <= v)
        others = min(score(bids, mid, v, least), score(asks, mid, v, least)); share = {}
        for name, d in (("1c", 0.01), ("half", v / 2)):
            lo, hi = max(mid - d, 0.01), min(mid + d, 0.99)
            ours = min(score([(lo, side / lo)], mid, v, least), score([(hi, side / (1 - hi))], mid, v, least))
            share[name] = ours / (ours + others) if ours else 0.0
        say(f"{e['slug'][-36:] + ' ' + m['groupItemTitle']:<44} {rate:5.0f} {least:4.0f} {v * 100:4.1f}c {bb:6.3f} {ba:6.3f} {usd_b:13,.0f} {usd_a:13,.0f} {share['1c']:8.0%} {share['half']:10.0%} {share['1c'] * rate:8.1f} {share['half'] * rate:10.1f}")
        row.update(bid=bb, ask=ba, bids_in_band=usd_b, asks_in_band=usd_a, share=share, pay_1c=share["1c"] * rate, pay_half=share["half"] * rate)
        t = total[(x, over)]; t[0] += 1; t[1] += rate; t[2] += usd_b; t[3] += usd_a; t[4] += share["1c"] * rate; t[5] += share["half"] * rate
    else:
        say(f"{e['slug'][-36:] + ' ' + m['groupItemTitle']:<44} {rate:5.0f}   no two-sided book"); t = total[(x, over)]; t[0] += 1; t[1] += rate
    result["markets"].append(row)
say(); say("By series and phase (one snapshot):")
for (x, over), t in sorted(total.items(), key=lambda kv: (kv[0][1], kv[0][0])):
    say(f"  {x[-28:]:<28} {'week over, count not out' if over else 'week running':<25} {t[0]:>2} markets, pool ${t[1]:>4,.0f}/day; resting in band ${t[2]:>6,.0f} bids, ${t[3]:>6,.0f} asks; ${side} a side in every one: ${t[4]:>5,.0f}/day at 1c, ${t[5]:>5,.0f}/day at half the band")
for over in (False, True):
    t = [sum(v[k] for (x, o), v in total.items() if o == over) for k in range(6)]
    best = sorted((r for r in result["markets"] if r["week_over"] == over and "share" in r), key=lambda r: -r["pay_half"])[:HOLD]
    say(f"  ALL, {'week over, count not out' if over else 'week running':<25} {t[0]:>2} markets, pool ${t[1]:,.0f}/day; resting in band ${t[2]:,.0f} bids, ${t[3]:,.0f} asks; "
        f"a ${ACCOUNT} account in the {len(best)} that pay most: ${sum(r['pay_1c'] for r in best):,.0f}/day at 1c, ${sum(r['pay_half'] for r in best):,.0f}/day at half the band "
        f"(their pool ${sum(r['rate'] for r in best):,.0f}/day, of which ${sum(r['rate'] for r in best if not r['bids_in_band'] + r['asks_in_band']):,.0f} on bands nobody is in)")
    result["all_over" if over else "all_running"] = {"markets": t[0], "pool": t[1], "bids_in_band": t[2], "asks_in_band": t[3], "account_1c": sum(r["pay_1c"] for r in best), "account_half": sum(r["pay_half"] for r in best)}

# 2. who makes these markets, and what being filled cost them (settled weeks, every fill of the event's life)
say(); say(f"Resting fills in the last {WEEKS} settled weeks of each series, held to settlement (before rewards and the fee rebate):")
alltime, result["makers"] = collections.Counter(), []
for x in SERIES:
    pnl, usd, n_weeks, taker_usd = collections.Counter(), collections.Counter(), 0, 0.0
    for e in [e for e in events[x] if e["closed"]][-WEEKS:]:
        pays = {}
        for m in e["markets"]:
            ids, px = json.loads(m["clobTokenIds"]), json.loads(m["outcomePrices"]); pays[ids[0]], pays[ids[1]] = px[0] == "1", px[1] == "1"
        got = {}
        for taker in ("true", "false"):
            got[taker], cursor = [], None
            while True:
                j = get(DATA + "/trades", condition=",".join(m["conditionId"] for m in e["markets"]), limit=500, takerOnly=taker, **({"cursor": cursor} if cursor else {}))
                got[taker] += j["data"]; cursor = j["pagination"].get("next_cursor")
                if not cursor or not j["data"]: break
        key = lambda t: (t["transaction_hash"], t["token_id"], t["side"], round(t["price"], 4), round(t["size"], 4), t["proxy_wallet"])
        took = collections.Counter(key(t) for t in got["true"]); n_weeks += 1; taker_usd += sum(t["price"] * t["size"] for t in got["true"])
        for t in got["false"]:
            if took[key(t)] > 0: took[key(t)] -= 1; continue      # a taker fill, not a resting one
            gain = (pays[t["token_id"]] - t["price"]) * t["size"] * (1 if t["side"] == "BUY" else -1)
            pnl[t["proxy_wallet"]] += gain; usd[t["proxy_wallet"]] += t["price"] * t["size"]; alltime[t["proxy_wallet"]] += t["price"] * t["size"]
    top = sorted(usd.values(), reverse=True); all_usd = sum(top) or 1
    say(f"  {x[-28:]:<28} {n_weeks} weeks, taker volume ${taker_usd:>7,.0f}: {len(usd):>3} resting wallets, the largest {top[0] / all_usd:.0%}, largest three {sum(top[:3]) / all_usd:.0%} of resting dollars; "
        f"makers' result ${sum(pnl.values()):>+7,.0f} = ${sum(pnl.values()) / n_weeks:>+6,.0f} a week; {sum(v > 0 for v in pnl.values())} of {len(pnl)} wallets ahead; the three largest made ${sum(pnl[w] for w, _ in usd.most_common(3)):+,.0f}")
    result["makers"].append({"series": x, "weeks": n_weeks, "taker_usd": taker_usd, "wallets": len(usd), "top1": top[0] / all_usd, "top3": sum(top[:3]) / all_usd, "makers_pnl": sum(pnl.values()), "ahead": sum(v > 0 for v in pnl.values())})
top = sorted(alltime.values(), reverse=True)
say(f"  ALL five series: {len(alltime)} distinct resting wallets; the largest {top[0] / sum(top):.0%}, the largest three {sum(top[:3]) / sum(top):.0%}, the largest ten {sum(top[:10]) / sum(top):.0%} of resting dollars; "
    f"makers' result ${sum(r['makers_pnl'] for r in result['makers']):+,.0f} over {WEEKS} weeks = ${sum(r['makers_pnl'] for r in result['makers']) / WEEKS / 7:+,.0f} a day")
json.dump(result, open(OUT + "/ship_rewards.json", "w"), indent=1)
open(OUT + "/ship_rewards.txt", "w").write("\n".join(lines) + "\n")
