"""Step 4: test-window trades of the selected wallets -> copy signals -> prices around each signal.

Signal = the FIRST buy fill of a (wallet, outcome token) inside the test window [T-30d, T), provided the
wallet bought >= $100 of that token within 60 s of that first fill (so dust and resting-order crumbs are ignored).
Later adds to the same token are the same bet and are not counted again.
Up to MAX_SIG signals per wallet are drawn at random (seed 7) so that one hyperactive wallet cannot dominate.

For each sampled signal (first fill at t0):
  * CLOB /prices-history fidelity=1 over [t0-600, t0+2000]: midpoint just before t0 and at t0+1m, +5m, +30m
    (a midpoint counts only if it is no more than 180 s old at the target time).
  * mark 24 h after t0: Data API /v2/prices-history as_of=t0+86400 (replaced by the payout if resolved by then).
  * resolution (payouts, resolved_at) from /v2/resolutions, fee schedule from Gamma.
Usage: python3 step4_signals.py <group>   (group = key in selected.json)
"""
import sys, random
from bisect import bisect_right
from collections import defaultdict
from common import *

GROUP = sys.argv[1]
MAX_SIG = int(sys.argv[2]) if len(sys.argv) > 2 else 40
MAX_PAGES = 8  # 8,000 fills; wallets beyond that are flagged 'truncated' (only their most recent fills are seen)
wallets = load("selected.json")[GROUP]
rng = random.Random(7)

def user_trades(w, taker_only):
    rows, cursor, trunc = [], None, False
    for page in range(MAX_PAGES):
        params = dict(user=w, start=TEST_START, end=TEST_END - 1, limit=1000, taker_only=taker_only)
        if cursor:
            params["cursor"] = cursor  # the cursor does not carry the user filter; restate every parameter
        j = get(DATA + "/trades", **params)
        if not j:
            break
        rows += j["data"]
        cursor = j["pagination"].get("next_cursor")
        if not j["pagination"].get("has_more") or not cursor:
            break
    else:
        trunc = True
    return rows, trunc

import os
def wallet_signals(w):
    path = f"{DIR}/cache/{w}.json"
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    out = _wallet_signals(w)
    with open(path, "w") as f:
        json.dump(out, f)
    return out

def _wallet_signals(w):
    allrows, trunc = user_trades(w, "false")
    takerrows, _ = user_trades(w, "true")
    taker_keys = {(r["transaction_hash"], r["token_id"], r["side"], round(r["size"], 4)) for r in takerrows}
    rows = [r for r in allrows if r["proxy_wallet"].lower() == w.lower() and TEST_START <= r["timestamp"] < TEST_END]
    by_tok = defaultdict(list)
    for r in rows:
        if r["side"] == "BUY":
            by_tok[r["token_id"]].append(r)
    sigs = []
    for tok, rs in by_tok.items():
        rs.sort(key=lambda r: r["timestamp"])
        t0 = rs[0]["timestamp"]
        first = [r for r in rs if r["timestamp"] <= t0 + 60]
        cash = sum(r["size"] * r["price"] for r in first)
        shares = sum(r["size"] for r in first)
        if cash < 100:
            continue
        f = rs[0]
        sigs.append({"wallet": w, "token": tok, "condition": f["condition_id"], "event": f["event_slug"] or f["slug"], "title": f["title"],
                     "outcome_index": f["outcome_index"], "t0": t0, "lead_px": cash / shares, "lead_cash_60s": round(cash, 2),
                     "lead_cash_window": round(sum(r["size"] * r["price"] for r in rs), 2), "lead_fills": len(rs),
                     "first_is_taker": (f["transaction_hash"], f["token_id"], f["side"], round(f["size"], 4)) in taker_keys})
    summary = {"wallet": w, "fills": len(rows), "buy_fills": sum(len(v) for v in by_tok.values()), "sell_fills": sum(r["side"] == "SELL" for r in rows),
               "tokens_bought": len(by_tok), "signals": len(sigs), "truncated": trunc,
               "first_fill_ts": min((r["timestamp"] for r in rows), default=None),
               "signal_days": sorted({(s["t0"] - TEST_START) // DAY for s in sigs}),
               "signal_times": sorted(s["t0"] for s in sigs)}
    return summary, sigs

def price_window(sig):
    t0 = sig["t0"]
    j = get(CLOB + "/prices-history", market=sig["token"], startTs=t0 - 600, endTs=t0 + 2000, fidelity=1)
    pts = sorted((int(x["t"]), float(x["p"])) for x in ((j or {}).get("history") or []))
    ts = [t for t, _ in pts]
    def at(target, strict=False):
        i = bisect_right(ts, target - (1 if strict else 0)) - 1
        if i < 0 or target - ts[i] > 180:
            return None
        return pts[i][1]
    sig["n_pts"] = len(pts)
    sig["mid_before"] = at(t0, strict=True)
    for name, d in (("m1", 60), ("m5", 300), ("m30", 1800)):
        sig[name] = at(t0 + d)
    k = get(DATA + "/prices-history", token_id=sig["token"], as_of=min(t0 + 86400, TEST_END + 3600))
    d = (k or {}).get("data") or []
    sig["mark24"] = d[-1]["price"] if d else None
    sig["mark24_ts"] = d[-1]["timestamp"] if d else None
    return sig

summaries, signals = [], []
res = pmap(wallet_signals, wallets)
for summary, sigs in res:
    summaries.append(summary)
    signals += rng.sample(sigs, min(MAX_SIG, len(sigs)))
dump(f"wallet_trades_{GROUP}.json", summaries)
print(GROUP, "wallets", len(wallets), "signals total", sum(s["signals"] for s in summaries), "sampled", len(signals), flush=True)

done = []
for i in range(0, len(signals), 150):
    done += pmap(price_window, signals[i:i + 150])
    print(len(done), flush=True)

conds = sorted({s["condition"] for s in done})
resol, fee = {}, {}
for i in range(0, len(conds), 20):
    chunk = conds[i:i + 20]
    j = get(DATA + "/resolutions", condition=",".join(chunk))
    for r in (j or {}).get("data") or []:
        resol[r["condition_id"]] = {"status": r.get("status"), "payouts": r.get("payouts"), "resolved_at": r.get("resolved_at")}
    for closed in ("true", "false"):
        ms = get(GAMMA + "/markets", condition_ids=chunk, closed=closed, limit=100) or []
        for m in ms:
            fee[m["conditionId"]] = {"feeType": m.get("feeType"), "rate": ((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0,
                                     "exponent": (m.get("feeSchedule") or {}).get("exponent"), "closed": m.get("closed"), "closedTime": m.get("closedTime"),
                                     "endDate": m.get("endDate"), "outcomePrices": m.get("outcomePrices"), "volume": m.get("volume"),
                                     "bestBid": m.get("bestBid"), "bestAsk": m.get("bestAsk")}
for s in done:
    s["resolution"] = resol.get(s["condition"])
    s["market"] = fee.get(s["condition"])
dump(f"signals_{GROUP}.json", done)
print("saved", len(done), "resolutions", len(resol), "gamma", len(fee), "of", len(conds))
