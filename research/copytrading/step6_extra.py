"""Step 6: wallet-level view of the copy markout and a few practicality numbers (no API calls).

Follower return used here: buy 5 minutes after the leader's first fill at mid + 1c, pay the taker fee,
hold to resolution; unresolved positions marked at the current Gamma price."""
import json, statistics as st
from collections import defaultdict
from common import *

def follower_ret(s, key="m5", h=0.01):
    mk, res = s.get("market") or {}, s.get("resolution") or {}
    if mk.get("rate") is None or s.get(key) is None or not (0.02 <= s[key] <= 0.98): return None
    p = min(s[key] + h, 0.999); fee = mk["rate"] * (1 - p)
    pay = res.get("payouts")
    if res.get("status") == "resolved" and pay and sum(pay) > 0: v = pay[s["outcome_index"]] / sum(pay)
    else:
        try: v = float(json.loads(mk.get("outcomePrices") or "[]")[s["outcome_index"]])
        except Exception: return None
    return v / p - 1 - fee

detail = load("selected_detail.json")
for g in ("top", "top_slow", "control"):
    sigs = load(f"signals_{g}.json"); summ = {s["wallet"]: s for s in load(f"wallet_trades_{g}.json")}
    byw = defaultdict(list)
    for s in sigs:
        r = follower_ret(s)
        if r is not None: byw[s["wallet"]].append(r)
    means = {w: st.mean(v) for w, v in byw.items() if len(v) >= 5}
    allv = [r for v in byw.values() for r in v]; n = len(allv); m = st.mean(allv)
    # wallet-clustered SE (harsher than event clustering: one wallet = one cluster)
    se_w = (sum((sum(r - m for r in v)) ** 2 for v in byw.values()) * (len(byw) / (len(byw) - 1))) ** 0.5 / n
    wm = sorted(means.values())
    print(f"\n{g}: follower +5m mid+1c after fee, n={n} signals, {len(byw)} wallets: mean {m:+.2%}, wallet-clustered SE {se_w:.2%} (95% CI {m-1.96*se_w:+.1%} .. {m+1.96*se_w:+.1%})")
    print(f"   wallets with >=5 usable signals: {len(wm)}; with positive mean follower return: {sum(x > 0 for x in wm)} ({sum(x > 0 for x in wm)/len(wm):.0%}); median wallet mean {st.median(wm):+.2%}; best {wm[-1]:+.1%}, worst {wm[0]:+.1%}")
    inactive = [w for w, s in summ.items() if s["signals"] == 0]
    print(f"   leaders that produced no copy signal at all in the test window: {len(inactive)}/{len(summ)}")
    # does selection-window rank inside the group predict the follower return? (top 10 of the group vs the rest)
    order = [x["wallet"] for x in detail[g]]
    first10 = [r for w in order[:10] for r in byw.get(w, [])]; rest = [r for w in order[10:] for r in byw.get(w, [])]
    if first10 and rest: print(f"   group's first 10 wallets by selection P&L: mean {st.mean(first10):+.2%} (n={len(first10)}); remaining 30: {st.mean(rest):+.2%} (n={len(rest)})")
    hf = {w for w, s in summ.items() if s["truncated"]}
    a = [r for w, v in byw.items() if w in hf for r in v]; b = [r for w, v in byw.items() if w not in hf for r in v]
    if a and b: print(f"   wallets with >8k fills in 30d (bots): mean {st.mean(a):+.2%} (n={len(a)}); others: {st.mean(b):+.2%} (n={len(b)})")
    # cost stack at the typical entry
    px = [s["m5"] for s in sigs if s.get("m5") and 0.02 <= s["m5"] <= 0.98 and (s.get("market") or {}).get("rate") is not None]
    fees = [s["market"]["rate"] * (1 - s["m5"]) for s in sigs if s.get("m5") and 0.02 <= s["m5"] <= 0.98 and (s.get("market") or {}).get("rate") is not None]
    print(f"   mean taker fee per $ staked {st.mean(fees):.2%}; a 1c half-spread costs {st.mean(0.01 / p for p in px):.2%} per $ at these prices")
    # capital lock-up for a $1,000 follower staking $20 per signal on the untruncated leaders
    per_day = sum(s["signals"] for s in summ.values() if not s["truncated"]) / 30
    unres = sum(1 for s in sigs if (s.get("resolution") or {}).get("status") != "resolved" and (s.get("market") or {}).get("closed") is not True) / len(sigs)
    print(f"   {per_day:.0f} signals/day from the non-bot leaders -> ${per_day*20:,.0f}/day at $20 a signal; {unres:.0%} of signals are still unresolved today, i.e. ~${per_day*20*unres:,.0f}/day goes into slow markets")
