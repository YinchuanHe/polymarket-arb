"""Download one account's positions and its trades in the markets collected by collect.py.

    python research/crypto_targets/account_pull.py WORK 0xWALLET

Public endpoints only. Writes WORK/wallet_positions_all.json and WORK/wallet_trades.jsonl,
which account_xray.py reads. The wallet address is an argument and is not stored in this repository.
"""
import sys, json, time
from concurrent.futures import ThreadPoolExecutor
import requests
W, U = sys.argv[1], sys.argv[2].lower()
API = "https://data-api.polymarket.com/v2"
def get(path, params):
    for attempt in range(5):
        try:
            r = requests.get(API + path, params=params, headers={"User-Agent": "pmarb-scanner/0.1"}, timeout=40)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1.5 + attempt)
    return {}
def pages(path, params, limit, most=80):
    out, cursor = [], None
    for _ in range(most):
        q = {**params, "limit": limit, **({"cursor": cursor} if cursor else {})}  # the cursor does not carry the filters
        j = get(path, q); data = j.get("data") or []
        out += data; cursor = (j.get("pagination") or {}).get("next_cursor")
        if not data or not cursor: break
    return out
stats = get("/user-stats", {"user": U}).get("data", {})
print("lifetime:", {k: round(v) for k, v in (stats.get("all_time_pnl") or {}).items() if isinstance(v, (int, float)) and k != "timestamp"})
positions = pages("/positions", {"user": U, "status": "closed"}, 500) + pages("/positions", {"user": U, "include_archived": "true"}, 500)
json.dump(positions, open(f"{W}/wallet_positions_all.json", "w"))
markets = {json.loads(line)["cid"] for line in open(f"{W}/markets.jsonl")}
mine = sorted({p["condition_id"] for p in positions} & markets)
print("positions", len(positions), "| markets also in this dataset", len(mine))
def pull(cid):
    return cid, pages("/trades", {"user": U, "condition": cid, "taker_only": "false"}, 1000, most=20)
n = 0
with open(f"{W}/wallet_trades.jsonl", "w") as f, ThreadPoolExecutor(4) as ex:
    for cid, rows in ex.map(pull, mine):
        f.write(json.dumps({"cid": cid, "trades": rows}) + "\n"); n += len(rows)
print("trades", n)
