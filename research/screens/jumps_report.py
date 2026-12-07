import sys, json, collections
R = json.load(open(sys.argv[1] + "/jumps.json"))
ev = []
for m in R:
    P = dict(m["path"]); ts = sorted(P)
    last = -10**9
    for t in ts:
        if t - 1 not in P or t - last < 60: continue           # one event an hour per market
        d = P[t] - P[t - 1]
        if abs(d) < 0.03 or not 0.05 <= P[t] <= 0.95: continue
        if t - 6 in P and abs(P[t - 1] - P[t - 6]) > 0.02: continue   # quiet before the move
        f = {h: (P[t + h] - P[t]) * (1 if d > 0 else -1) for h in (1, 5, 30, 120) if t + h in P}
        if 30 in f: ev.append({"slug": m["slug"], "day": t // 1440, "size": abs(d), **{f"f{h}": v for h, v in f.items()}}); last = t
print(f"markets {len(R)}, minutes of price {sum(len(m['path']) for m in R):,}, jumps of 3c or more in a minute after a quiet 5 minutes: {len(ev)} in {len({e['slug'] for e in ev})} markets")
def stat(key, X):
    X = [e for e in X if key in e]; d = collections.defaultdict(list)
    for e in X: d[e["day"]].append(e[key])
    v = [sum(x) for x in d.values()]; n = len(v); m = sum(v) / n; sd = (sum((x - m) ** 2 for x in v) / (n - 1)) ** .5
    return sum(e[key] for e in X) / len(X), m / (sd / n ** .5), len(X)
for name, X in (("all jumps", ev), ("3c to 5c", [e for e in ev if e["size"] < .05]), ("5c or more", [e for e in ev if e["size"] >= .05])):
    if len(X) < 10: continue
    print(f"   {name:<12}" + "".join(f"  after {h:>3} min: {stat(f'f{h}', X)[0]:+.4f} (t {stat(f'f{h}', X)[1]:+.1f})" for h in (1, 5, 30, 120)) + f"   n {len(X)}")
print("   positive = the price kept going the way it jumped; negative = it came back. Midpoint prices, no spread or fee taken off.")
