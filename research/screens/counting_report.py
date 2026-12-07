import sys, json, collections
R = json.load(open(sys.argv[1] + "/counting.json"))
print(f"bins {len(R)} in {len({r['event'] for r in R})} closed events: {dict(collections.Counter(r['series'] for r in R))}")
for hours in ("48", "24", "6"):
    X = [r for r in R if r["px"].get(hours) is not None]
    print(f"   {hours} hours before the end, bins with a price: {len(X)}")
    for lo, hi in [(0, .02), (.02, .1), (.1, .3), (.3, .6), (.6, .9), (.9, 1.01)]:
        Z = [r for r in X if lo <= r["px"][hours] < hi]
        if Z: p = sum(r["px"][hours] for r in Z) / len(Z); w = sum(r["won"] for r in Z) / len(Z); print(f"      price {lo:.2f}-{min(hi, 1):.2f}: n {len(Z):>4} in {len({r['event'] for r in Z}):>3} events  price {p:.3f}  won {w:.3f}  difference {w - p:+.3f}")
