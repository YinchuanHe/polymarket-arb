"""Step 2: per-wallet P&L in the selection and test windows from /v2/user-pnl (daily cumulative series).

position_pnl = realised market P&L + unrealised marks, net of fees paid, excluding rebates/rewards
(a follower does not receive the leader's rebates). Window P&L = value at window end - value at window start.
volume_usdc and trade_count are cumulative too, so window volume/trade counts come the same way.
"""
from bisect import bisect_right
from common import *

pool = load("pool.json")
wallets = list(dict.fromkeys([x["wallet"] for x in pool["A"]] + [x["wallet"] for x in pool["lb_month_pnl"]] + [x["wallet"] for x in pool["lb_month_vol"]]))
print("wallets:", len(wallets), flush=True)
FIELDS = ("position_pnl", "economic_pnl", "realized_pnl", "unrealized_pnl", "wallet_income", "fees_paid", "volume_usdc", "trade_count")
CUTS = {"t60": SEL_START, "t30": SEL_END, "t0": TEST_END}

def one(w):
    j = get(DATA + "/user-pnl", user=w, interval="all", fidelity="1d")
    pts = ((j or {}).get("data") or {}).get("points") or []
    if not pts:
        return {"wallet": w, "n_points": 0}
    ts = [p["timestamp"] for p in pts]
    rec = {"wallet": w, "n_points": len(pts), "first_ts": ts[0], "last_ts": ts[-1]}
    for name, cut in CUTS.items():
        i = bisect_right(ts, cut) - 1
        rec[name] = {f: (pts[i].get(f) or 0.0) for f in FIELDS} if i >= 0 else {f: 0.0 for f in FIELDS}
    # daily position_pnl changes inside the selection window: share of up days (a crude "win rate")
    days = [(pts[k]["position_pnl"] or 0) - (pts[k - 1]["position_pnl"] or 0) for k in range(1, len(pts)) if SEL_START < ts[k] <= SEL_END]
    moved = [d for d in days if abs(d) > 1e-6]
    rec["sel_up_day_share"] = (sum(d > 0 for d in moved) / len(moved)) if moved else None
    rec["sel_active_days"] = len(moved)
    return rec

out = []
for i in range(0, len(wallets), 150):
    out += pmap(one, wallets[i:i + 150])
    print(len(out), flush=True)
    dump("wallet_pnl.json", out)
