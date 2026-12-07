import sys, json, collections
R = [r for r in json.load(open(sys.argv[1] + "/kalshi_sports.json"))]
miss = collections.Counter(r["miss"] for r in R if "miss" in r); G = [r for r in R if r.get("at")]
print(f"settled Kalshi games (NBA, NFL, NHL): {len(R)}; matched to a Polymarket moneyline with prices on both: {len(G)}; not matched: {dict(miss)}")
print(f"   median volume a game: Polymarket ${sorted(r['pm_volume'] for r in G)[len(G) // 2]:,.0f}, Kalshi {sorted(r['kalshi_volume'] for r in G)[len(G) // 2]:,.0f} contracts; Polymarket fee rate {collections.Counter(r['fee'] for r in G).most_common(2)}")
for mins in ("180", "60", "10"):
    X = [r for r in G if mins in r["at"]]
    if not X: continue
    gap = sorted(abs(r["at"][mins]["pm"] - (r["at"][mins]["kbid"] + r["at"][mins]["kask"]) / 2) for r in X); ks = sorted(r["at"][mins]["kask"] - r["at"][mins]["kbid"] for r in X)
    out = [r for r in X if r["at"][mins]["pm"] < r["at"][mins]["kbid"] - 0.01 or r["at"][mins]["pm"] > r["at"][mins]["kask"] + 0.01]
    q = lambda v, f: v[int(len(v) * f)]
    print(f"   {mins:>3} min before the start: n {len(X)}  |Polymarket - Kalshi mid| median {q(gap, .5):.3f}, 90th {q(gap, .9):.3f}, 99th {q(gap, .99):.3f}; Kalshi spread median {q(ks, .5):.3f}; Polymarket more than 1c outside Kalshi's bid-ask: {len(out)} ({len(out) / len(X):.1%})")
# when they disagree by 2c or more at 60 min, who is right, and does Polymarket move to Kalshi?
X = [r for r in G if "60" in r["at"] and "10" in r["at"]]
big = [r for r in X if abs(r["at"]["60"]["pm"] - (r["at"]["60"]["kbid"] + r["at"]["60"]["kask"]) / 2) >= 0.02]
if big:
    mv = []; edge = []
    for r in big:
        k = (r["at"]["60"]["kbid"] + r["at"]["60"]["kask"]) / 2; g = k - r["at"]["60"]["pm"]; s = 1 if g > 0 else -1
        mv.append(s * (r["at"]["10"]["pm"] - r["at"]["60"]["pm"]) / abs(g))
        p = r["at"]["60"]["pm"] if s > 0 else 1 - r["at"]["60"]["pm"]; won = r["won"] if s > 0 else not r["won"]
        edge.append(won - p - r["fee"] * p * (1 - p))
    se = (sum((e - sum(edge) / len(edge)) ** 2 for e in edge) / (len(edge) - 1) / len(edge)) ** .5
    print(f"   games 2c or more apart an hour before: {len(big)} of {len(X)}; Polymarket closes {sum(mv) / len(mv):.0%} of the gap by 10 minutes before; buying Polymarket's cheap side at its midpoint and holding: {sum(edge) / len(edge):+.3f} a share after the fee (se {se:.3f})")
bs = lambda key: sum((r["won"] - key(r)) ** 2 for r in X) / len(X)
print(f"   accuracy an hour before (mean squared error, lower is better): Polymarket {bs(lambda r: r['at']['60']['pm']):.4f}, Kalshi {bs(lambda r: (r['at']['60']['kbid'] + r['at']['60']['kask']) / 2):.4f}, n {len(X)}")
