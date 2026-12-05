"""Screen: where do accounts with real trading profit and small fills cluster? Usage: leaderboard.py OUTDIR"""
import sys, json, time, requests, threading
from concurrent.futures import ThreadPoolExecutor
OUT = sys.argv[1]; API = "https://data-api.polymarket.com/v2"; loc = threading.local()
def get(path, params):
    if not hasattr(loc, "s"): loc.s = requests.Session(); loc.s.headers["User-Agent"] = "pmarb-scanner/0.1"
    for a in range(5):
        try:
            r = loc.s.get(API + path, params=params, timeout=40)
            if r.status_code == 200: return r.json()
            if r.status_code == 400: return {"error": r.text[:200]}
        except Exception: pass
        time.sleep(1 + 2 * a)
    return {}
cats = ["overall", "politics", "sports", "crypto", "culture", "weather", "economics", "tech", "finance", "mentions", "geopolitics", "esports"]
board = {}
for c in cats:
    rows, cursor = [], None
    for page in range(2):  # top 400 of the month in each category
        j = get("/leaderboard", {"limit": 200, "time_period": "month", "category": c, **({"cursor": cursor} if cursor else {})})
        if "error" in j: print(c, "not a category:", j["error"][:80], flush=True); break
        rows += j.get("data") or []; cursor = (j.get("pagination") or {}).get("next_cursor")
        if not cursor: break
    if rows: board[c] = rows; print(c, len(rows), flush=True)
users = sorted({r["user_id"] for rows in board.values() for r in rows})
def stats(u):
    d = get("/user-stats", {"user": u}) or {}; d = d.get("data") or d or {}; p = d.get("all_time_pnl") or {}
    return u, {"trades": d.get("trades"), "join": d.get("join_date"), **{k: p.get(k) for k in ("trade_pnl", "wallet_income", "economic_pnl", "volume_usdc", "trade_count", "fees_paid", "reward_income", "maker_rebate", "unrealized_pnl")}}
with ThreadPoolExecutor(8) as ex: st = dict(ex.map(stats, users))
json.dump({"board": board, "stats": st}, open(OUT + "/leaderboard.json", "w")); print("accounts", len(users), flush=True)
