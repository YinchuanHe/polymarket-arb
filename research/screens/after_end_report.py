import sys, json, collections
R = json.load(open(sys.argv[1] + "/after_end.json"))
def at(path, s):
    b = [p for t, p in path if t <= s]; return b[-1] if b else None
rows = [r for r in R if r["path"] and at(r["path"], -60) is not None]
print(f"daily 'above K' markets, 2026-10-20 to 2026-12-05, four coins: {len(R)}; with prices around the deciding minute: {len(rows)}")
# markets still undecided a minute before: winning side priced 0.05-0.95
live = [r for r in rows if 0.05 <= at(r["path"], -60) <= 0.95]
print(f"winning side priced 0.05 to 0.95 one minute before the end: {len(live)} (the rest were already decided)")
for name, X in (("all", rows), ("close ones", live)):
    print(f"   {name}: winning side's price, mean and share of markets under 0.97")
    for s, lab in ((-60, "1 min before"), (60, "1 min after"), (300, "5 min after"), (1800, "30 min after"), (7200, "2 hours after")):
        v = [at(r["path"], s) for r in X]; v = [x for x in v if x is not None]
        if v: print(f"      {lab:<14} mean {sum(v) / len(v):.3f}   under 0.97: {sum(x < .97 for x in v) / len(v):.1%}   under 0.90: {sum(x < .90 for x in v) / len(v):.1%}   n {len(v)}")
late = [r for r in live if (at(r["path"], 300) or 1) < 0.97]
print(f"   close ones still under 0.97 five minutes after: {len(late)}; their volume median ${sorted(r['volume'] for r in late)[len(late) // 2] if late else 0:,.0f}; by coin {dict(collections.Counter(r['coin'] for r in late))}")
