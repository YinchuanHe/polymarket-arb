"""Resolved bundle positions of the leaderboard accounts, and leg prices at entry for a sample of the buyers'.

Usage: pull.py WORKDIR LEADERBOARD_JSON      (the second is written by research/screens/leaderboard.py)
Writes WORKDIR/positions.json, sample.json, tokens.json, hist.json. About 45 minutes; everything read is public.
"""
import sys, json, time, random, collections, requests, threading
from concurrent.futures import ThreadPoolExecutor
W, BOARD = sys.argv[1], sys.argv[2]; DATA = "https://data-api.polymarket.com/v2"; loc = threading.local()
def get(url, params):
    if not hasattr(loc, "s"): loc.s = requests.Session(); loc.s.headers["User-Agent"] = "pmarb-scanner/0.1"
    for a in range(5):
        try:
            r = loc.s.get(url, params=params, timeout=60)
            if r.status_code == 200: return r.json()
            if r.status_code == 400: return None
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None

# 1. Which leaderboard accounts have any bundle profit or loss.
users = sorted(json.load(open(BOARD))["stats"])
def bundle_pnl(u): return u, (((get(DATA + "/user-stats", {"user": u}) or {}).get("data") or {}).get("all_time_pnl") or {}).get("realized_combo_pnl")
with ThreadPoolExecutor(6) as ex: users = [u for u, c in ex.map(bundle_pnl, users) if c]
print("accounts with bundle profit or loss:", len(users), flush=True)

# 2. Their resolved bundle positions, at most 30,000 an account.
KEEP = ("combo_condition_id", "outcome_label", "proxy_wallet", "entry_avg_price_usdc", "gross_entry_cost_usdc", "entry_fees_usdc", "realized_payout_usdc", "status", "first_entry_at_micros", "legs_total")
def positions(u):
    out, cursor = [], None
    for _ in range(60):
        j = get(DATA + "/positions/combos", {"user": u, "cursor": cursor} if cursor else {"user": u, "limit": 500, "status": "RESOLVED_WIN,RESOLVED_LOSS,RESOLVED_PARTIAL"})
        if not j: break
        for p in j["data"]:
            out.append({**{k: p.get(k) for k in KEEP}, "legs": [{"slug": l["market"]["slug"], "event": l["market"]["event"]["event_slug"], "oi": l["leg_outcome_index"]} for l in p["legs"]]})
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not cursor or not j["data"]: break
    return out
with ThreadPoolExecutor(6) as ex: P = [p for rows in ex.map(positions, users) for p in rows]
json.dump(P, open(W + "/positions.json", "w")); print("positions:", len(P), flush=True)

# 3. A sample of YES buys by accounts that do not quote (a quoter is an account holding 20 or more NO positions).
no = collections.Counter(p["proxy_wallet"] for p in P if p["outcome_label"] == "No")
quoters = {w for w, n in no.items() if n >= 20}
buys = [p for p in P if p["outcome_label"] == "Yes" and p["proxy_wallet"] not in quoters and p["first_entry_at_micros"] and p["status"] in ("RESOLVED_WIN", "RESOLVED_LOSS")]
random.seed(20261205); S = random.sample(buys, min(12000, len(buys))); json.dump(S, open(W + "/sample.json", "w"))

# 4. Each leg's CLOB token, then its last price at or before the entry time.
slugs = sorted({l["slug"] for p in S for l in p["legs"]})
def tokens(batch):
    out = {}
    for closed in ("true", "false"):
        for m in get("https://gamma-api.polymarket.com/markets", [("slug", x) for x in batch] + [("closed", closed), ("limit", 100)]) or []:
            out[m["slug"]] = json.loads(m.get("clobTokenIds") or "[]")
    return out
T = {}
with ThreadPoolExecutor(8) as ex:
    for o in ex.map(tokens, [slugs[i:i + 20] for i in range(0, len(slugs), 20)]): T.update(o)
json.dump(T, open(W + "/tokens.json", "w")); print("leg markets:", len(T), "of", len(slugs), flush=True)
need = collections.defaultdict(set)
for p in S:
    for l in p["legs"]:
        if l["oi"] in (0, 1) and len(T.get(l["slug"]) or []) == 2: need[T[l["slug"]][l["oi"]]].add(int(p["first_entry_at_micros"] / 1e6))
def history(item):
    token, times = item; times = sorted(times); groups, res = [[times[0]]], {}
    for t in times[1:]: groups[-1].append(t) if t - groups[-1][0] < 43200 else groups.append([t])
    for g in groups:
        h = (get("https://clob.polymarket.com/prices-history", {"market": token, "startTs": g[0] - 3600, "endTs": g[-1] + 60, "fidelity": 1}) or {}).get("history") or []
        for t in g:
            before = [x for x in h if x["t"] <= t]
            res[str(t)] = (before[-1]["p"], t - before[-1]["t"]) if before else None
    return token, res
with ThreadPoolExecutor(24) as ex: H = dict(ex.map(history, need.items()))
json.dump(H, open(W + "/hist.json", "w")); print("leg price series:", len(H), flush=True)
