"""Trial 22: short the perpetual, hold the share, collect funding. The rule and pass mark are in PLAN.txt. Usage: backtest.py WORKDIR"""
import sys, json, calendar, collections
from datetime import datetime, timezone, timedelta
D = json.load(open(sys.argv[1] + "/funding.json")); CAT = {i["symbol"]: i["category"] for i in D["instruments"]}
END = calendar.timegm((2026, 10, 20, 0, 0, 0)) // 3600          # hours from here on were read by the screen
COST, BAR = 0.0012, 0.10
def premium(rate, scale):
    y = 8 * rate / scale
    return y + 0.0005 if y > 0.0001 else y - 0.0005 if y < 0.0001 else 0.0001
def decisions(first, last):
    d = datetime.fromtimestamp(first * 3600, timezone.utc).replace(hour=15, minute=0, second=0, microsecond=0)
    while d.timestamp() // 3600 <= last:
        if d.weekday() < 5 and d.timestamp() // 3600 >= first: yield int(d.timestamp() // 3600)
        d += timedelta(days=1)
def run(sym, end=END, always=False):
    scale = 1.0 if CAT[sym] == "crypto" else 0.5
    F = {ts // 3600000: r for ts, r in D["funding"][sym] if ts // 3600000 < end}
    if len(F) < 400: return []
    ds = list(decisions(min(F) + 168, max(F))); out, held = [], False
    for d0, d1 in zip(ds, ds[1:]):
        look = [F[h] for h in range(d0 - 168, d0) if h in F]
        want = always or (len(look) >= 120 and sum(look) / len(look) * 8760 > BAR)
        if d0 not in F or d1 not in F: want = False
        pnl = 0.0
        if want:
            pnl = sum(F.get(h, 0.0) for h in range(d0 + 1, d1 + 1)) + premium(F[d0], scale) - premium(F[d1], scale)
            if not held: pnl -= COST
        if held and not want: out[-1]["pnl"] -= COST                # the close is charged to the last period held
        out.append({"sym": sym, "d0": d0, "hours": d1 - d0, "held": want, "pnl": pnl, "funding": sum(F.get(h, 0.0) for h in range(d0 + 1, d1 + 1)) if want else 0.0}); held = want
    if held: out[-1]["pnl"] -= COST
    return out
def report(name, syms, **kw):
    P = [p for s in syms for p in run(s, **kw)]; by = collections.defaultdict(list)
    for p in P:
        if p["held"]: by[p["d0"]].append(p)
    if len(by) < 10: print(f"{name}: too few periods held ({len(by)})"); return
    per = sorted((d0, sum(p["pnl"] for p in v) / len(v), sum(p["funding"] for p in v) / len(v), v[0]["hours"], len(v)) for d0, v in by.items())
    wk = collections.defaultdict(float)
    for d0, r, f, h, n in per: wk[d0 // 168] += r
    w = [wk[k] for k in sorted(wk)]; n = len(w); m = sum(w) / n; sd = (sum((x - m) ** 2 for x in w) / (n - 1)) ** .5
    hours = sum(h for _, _, _, h, _ in per); net = sum(r for _, r, *_ in per); gross = sum(f for _, _, f, *_ in per); span = sum(p["hours"] for p in run(syms[0], **kw)) if len(syms) == 1 else max(d for d, *_ in per) - min(d for d, *_ in per)
    half = n // 2; day = lambda t: datetime.fromtimestamp(t * 3600, timezone.utc).strftime("%Y-%m-%d")
    print(f"{name}: {day(per[0][0])} to {day(per[-1][0])}, {len(per)} periods held over {n} weeks, {sum(x[4] for x in per) / len(per):.1f} markets at a time, held {hours / max(span, 1):.0%} of the time")
    print(f"     funding alone {gross / hours * 8760:+.1%} a year; after premium changes and costs {net / hours * 8760:+.1%} a year while held; t {m / (sd / n ** .5):.1f} on weekly sums; halves {sum(w[:half]) / half * 52:+.1%} / {sum(w[half:]) / (n - half) * 52:+.1%} a year; worst week {min(w):+.2%}, weeks below zero {sum(x < 0 for x in w)} of {n}")
eq = sorted(s for s, c in CAT.items() if c in ("equity", "index") and D["funding"].get(s))
print(f"Hours before 2026-10-20 00:00 UTC only. Equity and index perpetuals with funding history: {len(eq)}")
report("THE RULE (equity and index, held when the last week paid over 10% a year)", eq)
print("\nFor description, no pass mark:")
report("always short, all equity and index", eq, always=True)
for s in ("NVDA-USD", "TSLA-USD", "SP500-USD", "NAS100-USD"):
    if s in CAT: report(f"the rule, {s} alone", [s])
report("the rule, crypto (hedge would be the coin itself)", sorted(s for s, c in CAT.items() if c == "crypto"))
print("\nThe hours the screen had already read (2026-10-20 onward), same rule, for comparison only:")
import copy
def later(name, syms):
    global D
    keep = D; D = copy.deepcopy(D)
    for s in syms: D["funding"][s] = [(ts, r) for ts, r in D["funding"][s] if ts // 3600000 >= END - 168]
    report(name, syms, end=10 ** 9); D = keep
later("the rule, equity and index", eq)
