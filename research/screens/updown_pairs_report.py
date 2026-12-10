"""Screen report: pairs across windows that end together, and the books late in a window, from updown_live.py's
record. Usage: updown_pairs_report.py OUTDIR

In the last five minutes of a 15-minute market a 5-minute market on the same coin ends at the same moment, on the
same price. If the 5-minute reference is at or above the 15-minute one, "15-minute Up + 5-minute Down" pays $1
whatever happens and $2 when the final price lands between the two references; otherwise the mirror pair does.
"""
import json
import sys
from collections import defaultdict

import numpy as np

out = sys.argv[1]
meta = json.load(open(f"{out}/meta.json"))
rows = [json.loads(line) for line in open(f"{out}/live.jsonl")]
fee = lambda p, rate: rate * p * (1 - p)  # noqa: E731
pairs = defaultdict(list)  # (coin, end) -> [seconds left, cost of the safe pair, size, gap between references in %]
for row in rows:
    for slug, (left, ub, ua, us, db, da, ds) in row["m"].items():
        m = meta[slug]
        if m["window"] != 900 or left > 300 or left < 0:
            continue
        coin = slug.split("-")[0]
        short = f"{coin}-updown-5m-{m['start'] + 600}"
        if short not in row["m"] or short not in meta or not m["beat"] or not meta[short]["beat"]:
            continue
        _, sub, sua, sus, sdb, sda, sds = row["m"][short]
        high = meta[short]["beat"] >= m["beat"]  # the 5-minute reference is the higher one
        long_ask, long_size = (ua, us) if high else (da, ds)       # 15-minute Up if high, else 15-minute Down
        short_ask, short_size = (sda, sds) if high else (sua, sus)  # 5-minute Down if high, else 5-minute Up
        if long_ask is None or short_ask is None:
            continue
        cost = long_ask + short_ask + fee(long_ask, m["rate"]) + fee(short_ask, meta[short]["rate"])
        pairs[(coin, m["start"] + 900)].append((left, cost, min(long_size, short_size), abs(meta[short]["beat"] / m["beat"] - 1) * 100))
span = (rows[-1]["t"] - rows[0]["t"]) / 60
print(f"{len(rows)} reads over {span:.0f} minutes; {len(pairs)} coin-windows with both markets and both references")
allp = np.array([p for v in pairs.values() for p in v])
if len(allp):
    print(f"cost of the pair that cannot pay less than $1, fees in: median {np.median(allp[:, 1]):.3f}, lowest {allp[:, 1].min():.3f}; "
          f"reads under 1.00: {np.mean(allp[:, 1] < 1):.2%}, under 0.99: {np.mean(allp[:, 1] < 0.99):.2%}")
    for coin in sorted({k[0] for k in pairs}):
        c = np.array([p for k, v in pairs.items() if k[0] == coin for p in v])
        under = c[c[:, 1] < 1]
        windows = sum(1 for k, v in pairs.items() if k[0] == coin and min(p[1] for p in v) < 1)
        print(f"  {coin}: {len(c)} reads in {sum(1 for k in pairs if k[0] == coin)} windows, lowest {c[:, 1].min():.3f}; under 1.00 in {len(under)} reads "
              f"({windows} windows)" + (f", median {100 * (1 - np.median(under[:, 1])):.1f}c under, median size {np.median(under[:, 2]):.0f} shares, "
                                        f"references a median {np.median(under[:, 3]):.3f}% apart" if len(under) else ""))
print("\nbooks by coin and window: median spread of the Up token in cents, median size at the best ask in shares (either side)")
stats = defaultdict(list)
for row in rows:
    for slug, (left, ub, ua, us, db, da, ds) in row["m"].items():
        if ub is not None and ua is not None and 30 < left:
            stats[(slug.split("-")[0], meta[slug]["window"])].append((100 * (ua - ub), min(us, ds), max(us, ds)))
for key in sorted(stats):
    a = np.array(stats[key])
    print(f"  {key[0]} {key[1] // 60}m: spread {np.median(a[:, 0]):.1f}c, smaller side {np.median(a[:, 1]):.0f}, larger side {np.median(a[:, 2]):.0f}")
