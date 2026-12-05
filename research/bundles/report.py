"""Bundle contracts: what buyers and quoters made, and the rule "buy below the product of the legs". Usage: report.py WORKDIR"""
import sys, json, collections, statistics
W = sys.argv[1]; P = json.load(open(W + "/positions.json")); S = json.load(open(W + "/sample.json")); T = json.load(open(W + "/tokens.json")); H = json.load(open(W + "/hist.json"))
day = lambda p: int(p["first_entry_at_micros"] / 1e6 // 86400)
def tstat(pairs):  # (day, value) -> t of the daily sums
    d = collections.defaultdict(float)
    for k, v in pairs: d[k] += v
    x = list(d.values()); n = len(x); m = sum(x) / n; sd = (sum((v - m) ** 2 for v in x) / (n - 1)) ** .5
    return m / (sd / n ** .5), n

print("1. All resolved bundle positions of the leaderboard accounts that hold any")
P = [p for p in P if p["first_entry_at_micros"]]
no = collections.Counter(p["proxy_wallet"] for p in P if p["outcome_label"] == "No"); quoters = {w for w, n in no.items() if n >= 20}
def side(name, R):
    cost = sum(p["gross_entry_cost_usdc"] for p in R); net = sum(p["realized_payout_usdc"] for p in R) - cost; fees = sum(p["entry_fees_usdc"] for p in R)
    acc = collections.defaultdict(float)
    for p in R: acc[p["proxy_wallet"]] += p["realized_payout_usdc"] - p["gross_entry_cost_usdc"]
    t, n = tstat((day(p), p["realized_payout_usdc"] - p["gross_entry_cost_usdc"]) for p in R)
    print(f"   {name:<44} {len(R):>7} positions  {len(acc):>4} accounts ({sum(v > 0 for v in acc.values())} ahead)  cost ${cost:>12,.0f}  net ${net:>+11,.0f} ({net / cost:+.1%}, t {t:.1f} over {n} days)  fees ${fees:,.0f}")
print(f"   positions {len(P)}, accounts {len({p['proxy_wallet'] for p in P})}, quoters (20 or more NO positions) {len(quoters)}")
side("buyers: YES, account does not quote", [p for p in P if p["outcome_label"] == "Yes" and p["proxy_wallet"] not in quoters])
side("quoters: NO (the other side of a buy)", [p for p in P if p["outcome_label"] == "No" and p["proxy_wallet"] in quoters])
side("quoters: YES (bought back from a seller)", [p for p in P if p["outcome_label"] == "Yes" and p["proxy_wallet"] in quoters])

print("\n2. Price paid against the product of the leg prices: a random sample of the buyers' positions")
R, left = [], collections.Counter()
for p in S:
    t = int(p["first_entry_at_micros"] / 1e6); before_fees = p["gross_entry_cost_usdc"] - p["entry_fees_usdc"]; product = 1.0
    if not p["entry_avg_price_usdc"] or before_fees <= 0: left["no entry price"] += 1; continue
    for l in p["legs"]:
        token = T[l["slug"]][l["oi"]] if l["oi"] in (0, 1) and len(T.get(l["slug"]) or []) == 2 else None
        h = (H.get(token) or {}).get(str(t)) if token else None
        if not h or h[1] > 1800: left["a leg with no price in the 30 minutes before"] += 1; product = None; break
        product *= h[0]
    if product is None: continue
    price = p["gross_entry_cost_usdc"] / (before_fees / p["entry_avg_price_usdc"])
    R.append({"day": day(p), "t": t, "price": price, "before_fees": p["entry_avg_price_usdc"], "product": product, "won": p["status"] == "RESOLVED_WIN", "wallet": p["proxy_wallet"],
              "cost": p["gross_entry_cost_usdc"], "net": p["realized_payout_usdc"] - p["gross_entry_cost_usdc"], "same": len({l["event"] for l in p["legs"]}) < len(p["legs"])})
print(f"   usable {len(R)} of {len(S)}; left out: {dict(left)}")
gap = sorted(r["price"] - r["product"] for r in R); q = lambda f: gap[int(len(gap) * f)]
print(f"   price with fees minus product: median {q(.5):+.4f}, 10th percentile {q(.1):+.4f}, 90th {q(.9):+.4f}; before fees the median is {statistics.median(r['before_fees'] - r['product'] for r in R):+.4f}")
def cut(name, X):
    if len(X) < 5: print(f"   {name:<40} n {len(X)}"); return
    n = len(X); won = sum(r["won"] for r in X) / n; price = sum(r["price"] for r in X) / n; product = sum(r["product"] for r in X) / n
    t, days = tstat((r["day"], r["won"] - r["price"]) for r in X); X = sorted(X, key=lambda r: r["t"]); half = lambda Z: sum(r["won"] - r["price"] for r in Z) / len(Z)
    cost = sum(r["cost"] for r in X); net = sum(r["net"] for r in X)
    print(f"   {name:<40} n {n:>5}  accounts {len({r['wallet'] for r in X}):>3}  price {price:.3f}  product {product:.3f}  won {won:.3f}  a share {won - price:+.4f} (t {t:.2f}, {days} days)  halves {half(X[:n // 2]):+.3f} / {half(X[n // 2:]):+.3f}  dollars {net:+,.0f} on {cost:,.0f}")
rule = [r for r in R if r["price"] <= r["product"] - 0.02]; top = collections.Counter(r["wallet"] for r in rule).most_common(1)
cut("every buy", R)
cut("THE RULE: price <= product - 0.02", rule)
cut("  the rule, without its biggest account", [r for r in rule if r["wallet"] != top[0][0]] if top else [])
cut("  the rule, price 0.10 to 0.90", [r for r in rule if .1 <= r["price"] <= .9])
cut("price within 2c of the product", [r for r in R if abs(r["price"] - r["product"]) < 0.02])
cut("price >= product + 0.02", [r for r in R if r["price"] >= r["product"] + 0.02])
cut("two legs from the same event", [r for r in R if r["same"]])
print(f"   buys that meet the rule: {len(rule) / len(R):.1%}, from {len({r['wallet'] for r in rule})} of {len({r['wallet'] for r in R})} accounts")
print("   how often bundles win, by product:")
for lo, hi in [(0, .05), (.05, .15), (.15, .3), (.3, .5), (.5, .7), (.7, 1.01)]:
    Z = [r for r in R if lo <= r["product"] < hi]
    if Z: print(f"      product {lo:.2f}-{min(hi, 1):.2f}: n {len(Z):>5}  product {sum(r['product'] for r in Z) / len(Z):.3f}  price {sum(r['price'] for r in Z) / len(Z):.3f}  won {sum(r['won'] for r in Z) / len(Z):.3f}")
