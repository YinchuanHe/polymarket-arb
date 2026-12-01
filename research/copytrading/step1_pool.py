"""Step 1: build the candidate wallet pool WITHOUT using any test-window outcome.

Pool A (primary): wallets that made large taker trades (>= $500 each) during the selection
window [T-60d, T-30d) in a sample of markets that ended in that window. Membership depends
only on selection-window activity.
  markets = top 150 by lifetime volume + 150 drawn at random (seed 7) from ranks 150..1999
  wallet kept if it has >= 2 such trades; pool = the 1000 wallets with most sampled cash
  plus 600 drawn at random (seed 7) from the remaining eligible wallets.

Pool B (contrast only, NOT used for selection): today's month leaderboards (PNL top 300,
VOLUME top 500). These are ranked on the test window itself, i.e. the biased thing to avoid.
"""
import random, datetime as dt
from collections import defaultdict
from common import *

iso = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def closed_markets(n):
    out = []
    while len(out) < n:
        page = get(GAMMA + "/markets", closed="true", end_date_min=iso(SEL_START), end_date_max=iso(SEL_END),
                   order="volumeNum", ascending="false", limit=100, offset=len(out))
        if not page:
            break
        out += page
        if len(page) < 100:
            break
    return out

mk = closed_markets(2000)
print("closed markets ending in selection window (top by volume):", len(mk), flush=True)
rng = random.Random(7)
sample = mk[:150] + rng.sample(mk[150:], min(150, max(0, len(mk) - 150)))
dump("pool_markets.json", [{k: m.get(k) for k in ("conditionId", "question", "volume", "endDate", "closedTime", "feeType")} for m in sample])

def big_trades(m):
    j = get(DATA + "/trades", condition=m["conditionId"], filter_type="CASH", filter_amount=500, limit=1000)
    rows = (j or {}).get("data") or []
    return [(r["proxy_wallet"], r["timestamp"], r["size"] * r["price"]) for r in rows if SEL_START <= r["timestamp"] < SEL_END]

cash, cnt, mkts = defaultdict(float), defaultdict(int), defaultdict(set)
for m, rows in zip(sample, pmap(big_trades, sample)):
    for w, ts, c in rows:
        cash[w] += c; cnt[w] += 1; mkts[w].add(m["conditionId"])
elig = sorted((w for w in cash if cnt[w] >= 2), key=lambda w: -cash[w])
poolA = elig[:1000] + rng.sample(elig[1000:], min(600, max(0, len(elig) - 1000)))
print("wallets seen:", len(cash), "with >=2 big trades:", len(elig), "pool A:", len(poolA), flush=True)

def board(sort_by, n):
    out, cursor = [], None
    while len(out) < n:
        j = get(DATA + "/leaderboard", cursor=cursor) if cursor else get(DATA + "/leaderboard", time_period="month", sort_by=sort_by, limit=min(1000, n))
        if not j: break
        out += j["data"]; cursor = j["pagination"].get("next_cursor")
        if not j["pagination"].get("has_more") or not cursor: break
    return out[:n]

lb_pnl = board("PNL", 300)
lb_vol = board("VOLUME", 500)
dump("pool.json", {
    "A": [{"wallet": w, "sampled_cash": round(cash[w], 2), "sampled_trades": cnt[w], "sampled_markets": len(mkts[w])} for w in poolA],
    "lb_month_pnl": [{"wallet": r["user_id"], "rank": r["rank"], "pnl": r["pnl"], "name": r["user_name"]} for r in lb_pnl],
    "lb_month_vol": [{"wallet": r["user_id"], "rank": r["rank"], "volume": r["volume"], "name": r["user_name"]} for r in lb_vol],
})
print("leaderboard month PNL:", len(lb_pnl), "VOLUME:", len(lb_vol))
