"""Step 3: choose wallets from selection-window data only, then measure persistence in the test window.

Eligible = pool A wallets with, INSIDE the selection window [T-60d, T-30d): volume >= $20k, >= 20 trades,
P&L moved on >= 5 days. Ranking = selection-window position P&L (marked equity change net of fees,
rebates excluded). 'top' = best 40; 'control' = 40 drawn at random (seed 7) from the other eligible wallets;
'top_slow' = best 40 among eligible wallets with <= 3000 trades in the selection window (<= 100 a day), i.e. leaders
a person or a simple bot could actually follow; the trade-count filter also uses the selection window only.
Nothing from the test window enters eligibility, ranking or the draw.
"""
import random, statistics as st
from common import *

pool = load("pool.json")
pnl = {r["wallet"]: r for r in load("wallet_pnl.json") if r.get("n_points")}
A = [x["wallet"] for x in pool["A"]]

def win(r, a, b, f):
    return r[b][f] - r[a][f]

rows = []
for w in A:
    r = pnl.get(w)
    if not r:
        continue
    rows.append({"wallet": w,
                 "sel_pnl": win(r, "t60", "t30", "position_pnl"), "sel_vol": win(r, "t60", "t30", "volume_usdc"), "sel_trades": win(r, "t60", "t30", "trade_count"),
                 "sel_days": r["sel_active_days"], "sel_up": r["sel_up_day_share"], "sel_income": win(r, "t60", "t30", "wallet_income"),
                 "test_pnl": win(r, "t30", "t0", "position_pnl"), "test_vol": win(r, "t30", "t0", "volume_usdc"), "test_trades": win(r, "t30", "t0", "trade_count"),
                 "test_income": win(r, "t30", "t0", "wallet_income"), "unreal_t0": r["t0"]["unrealized_pnl"]})
elig = [x for x in rows if x["sel_vol"] >= 20000 and x["sel_trades"] >= 20 and x["sel_days"] >= 5]
for x in elig:
    x["sel_roi"] = x["sel_pnl"] / x["sel_vol"]
    x["test_roi"] = x["test_pnl"] / x["test_vol"] if x["test_vol"] > 1000 else None
print(f"pool A wallets with a P&L series: {len(rows)}   eligible: {len(elig)}")

def rank(v):
    order = sorted(range(len(v)), key=lambda i: v[i]); r = [0.0] * len(v); i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]: j += 1
        for k in range(i, j + 1): r[order[k]] = (i + j) / 2
        i = j + 1
    return r
def spearman(a, b):
    ra, rb = rank(a), rank(b); ma, mb = st.mean(ra), st.mean(rb)
    num = sum((x - ma) * (y - mb) for x, y in zip(ra, rb)); den = (sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb)) ** 0.5
    return num / den if den else float("nan")

def describe(name, grp):
    act = [x for x in grp if x["test_vol"] > 1000]
    if not grp: return
    tp = [x["test_pnl"] for x in grp]
    agg_roi = sum(x["test_pnl"] for x in act) / sum(x["test_vol"] for x in act) if act else float("nan")
    rois = [x["test_roi"] for x in act]
    print(f"{name:<34} n={len(grp):>4} active_in_test={len(act):>4} ({len(act)/len(grp):.0%})  test P&L>0: {sum(t > 0 for t in tp)/len(grp):.0%}"
          f"  median test P&L ${st.median(tp):>10,.0f}  sum ${sum(tp):>13,.0f}  P&L/volume pooled {agg_roi:+.2%}  median {st.median(rois) if rois else float('nan'):+.2%}")

print("\n== persistence across all eligible wallets ==")
act = [x for x in elig if x["test_vol"] > 1000]
print(f"Spearman(selection P&L, test P&L), all eligible (inactive = 0 test P&L): {spearman([x['sel_pnl'] for x in elig], [x['test_pnl'] for x in elig]):+.3f}  n={len(elig)}")
print(f"Spearman(selection P&L, test P&L), active in test: {spearman([x['sel_pnl'] for x in act], [x['test_pnl'] for x in act]):+.3f}  n={len(act)}")
print(f"Spearman(selection ROI, test ROI), active in test: {spearman([x['sel_roi'] for x in act], [x['test_roi'] for x in act]):+.3f}  n={len(act)}")
print(f"Spearman(selection P&L, test ROI), active in test: {spearman([x['sel_pnl'] for x in act], [x['test_roi'] for x in act]):+.3f}  n={len(act)}")
up = [x for x in act if x["sel_up"] is not None]
print(f"Spearman(selection up-day share, test ROI): {spearman([x['sel_up'] for x in up], [x['test_roi'] for x in up]):+.3f}  n={len(up)}")
describe("all eligible", elig)
describe("selection P&L > 0", [x for x in elig if x["sel_pnl"] > 0])
describe("selection P&L <= 0", [x for x in elig if x["sel_pnl"] <= 0])

by_pnl = sorted(elig, key=lambda x: -x["sel_pnl"])
print("\n== by selection-window P&L decile (1 = best) ==")
n = len(by_pnl)
for d in range(10):
    describe(f"decile {d+1}", by_pnl[d * n // 10:(d + 1) * n // 10])
print("\n== by selection-window ROI (P&L / volume) decile, wallets with selection volume >= $50k ==")
by_roi = sorted([x for x in elig if x["sel_vol"] >= 50000], key=lambda x: -x["sel_roi"]); n2 = len(by_roi)
for d in range(10):
    describe(f"ROI decile {d+1}", by_roi[d * n2 // 10:(d + 1) * n2 // 10])

top = by_pnl[:40]
rng = random.Random(7)
control = rng.sample(by_pnl[40:], 40)
roi_top = by_roi[:40]
top_slow = [x for x in by_pnl if x["sel_trades"] <= 3000][:40]
print("\n== selected groups ==")
describe("top 40 by selection P&L", top)
describe("top 20 by selection P&L", top[:20])
describe("top 100 by selection P&L", by_pnl[:100])
describe("top 40 by selection ROI (vol>=50k)", roi_top)
describe("random control 40", control)
describe("top 40, <=3000 sel trades", top_slow)
describe("all eligible, <=3000 sel trades", [x for x in elig if x["sel_trades"] <= 3000])
describe("all eligible, >3000 sel trades", [x for x in elig if x["sel_trades"] > 3000])
# random-draw benchmark for the 'top 40' numbers: what does a random 40 look like?
sims = []
for _ in range(2000):
    g = rng.sample(elig, 40); sims.append(sum(x["test_pnl"] > 0 for x in g) / 40)
sims.sort(); print(f"share with test P&L>0 in random 40-wallet draws: median {sims[1000]:.0%}, 5th-95th pct {sims[100]:.0%}-{sims[1900]:.0%}")

print("\n== contrast: today's month leaderboard (ranked ON the test window) ==")
for key, label in (("lb_month_pnl", "leaderboard month PNL"),):
    lb = [pnl[x["wallet"]] for x in pool[key] if x["wallet"] in pnl]
    for k in (50, 100, 300):
        g = lb[:k]
        prior = [win(r, "t60", "t30", "position_pnl") for r in g]; cur = [win(r, "t30", "t0", "position_pnl") for r in g]
        newc = sum(1 for r in g if r["first_ts"] > SEL_START)
        print(f"{label} top {k}: P&L>0 in ranking window {sum(c > 0 for c in cur)/len(g):.0%}; P&L>0 in the PRIOR 30d {sum(p > 0 for p in prior)/len(g):.0%};"
              f" no trading history before T-60d: {newc}; median prior-30d P&L ${st.median(prior):,.0f}")

dump("persistence_rows.json", elig)
sel = {"top": [x["wallet"] for x in top], "control": [x["wallet"] for x in control], "top_slow": [x["wallet"] for x in top_slow]}
dump("selected.json", sel)
dump("selected_detail.json", {"top": top, "control": control, "roi_top": roi_top, "top_slow": top_slow})
print("\ntop 40 detail (selection window -> test window):")
for x in top:
    print(f"  {x['wallet']} sel P&L ${x['sel_pnl']:>12,.0f} vol ${x['sel_vol']:>13,.0f} trades {x['sel_trades']:>7.0f} | test P&L ${x['test_pnl']:>12,.0f} vol ${x['test_vol']:>13,.0f} trades {x['test_trades']:>7.0f}")
