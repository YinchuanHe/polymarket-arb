"""Report for index_updown.py. Usage: index_updown_report.py OUTDIR
For every taker BUY on a resolved daily market: what was paid, the fee, whether it won, and what an outside price
(Yahoo bars already complete at the time of the trade; 1-minute for the last week, else 5-minute) said at that moment.
Fair value = N(ln(price/reference) / (sd of 5-minute returns * sqrt(bars left to the close))). After the close the
outside price is the day's final close. Many markets on one day share one outcome, so the last columns go by day."""
import sys, json, re, math, bisect, calendar, time, statistics as S, collections
OUT = sys.argv[1]; M = json.load(open(OUT + "/markets.json")); PX = json.load(open(OUT + "/prices.json")); L = json.load(open(OUT + "/live.json"))
UND = {"spx": "^GSPC", "spy": "SPY", "ndx": "^NDX", "russell-2000": "^RUT", "dow-jones": "^DJI", "usa500": "^GSPC", "usa100": "^NDX", "usa30": "^DJI", "googl": "GOOGL", "open": "OPEN", "nflx": "NFLX"}
KIND = re.compile(r"^(.+?)-(daily-up-or-down|daily-up-down|open-daily-up-or-down|daily-close-uo|multi-strikes-weekly|up-or-down-15m|up-or-down-1h)$")
HALF = {"2026-11-27": 18}  # early close, hour UTC
def ts(s): return calendar.timegm(time.strptime(s[:19].replace(" ", "T"), "%Y-%m-%dT%H:%M:%S"))
def kind(m):
    u, k = KIND.match(m["series"]).groups(); idx = u in ("spx", "spy", "russell-2000", "dow-jones", "ndx")
    if k in ("up-or-down-15m", "up-or-down-1h"): return u, "intraday 15m/1h (Chainlink)"
    if k == "open-daily-up-or-down": return u, "index open up/down"
    if k in ("daily-close-uo", "multi-strikes-weekly"): return u, "index close above strike" if idx else "share close above strike"
    return u, "index close up/down" if idx else "share close up/down"
bars = {}
for sym, p in PX.items():
    pts = sorted({(t + 300, c) for t, o, c in p.get("x5", []) + p.get("m5", [])} | {(t + 60, c) for t, o, c in p.get("m1", [])})
    days = collections.defaultdict(list)
    for t, o, c in p.get("m5", []): days[time.strftime("%Y-%m-%d", time.gmtime(t))].append(c)
    r = [math.log(b / a) for v in days.values() for a, b in zip(v, v[1:]) if a > 0 and b > 0]
    d1 = [(time.strftime("%Y-%m-%d", time.gmtime(t)), c) for t, o, c in p.get("d1", [])]
    bars[sym] = {"t": [x[0] for x in pts], "c": [x[1] for x in pts], "sd": S.pstdev(r) if len(r) > 50 else None, "close": dict(d1), "prev": {b[0]: a[1] for a, b in zip(d1, d1[1:])}}
def outside(sym, t):
    b = bars[sym]; i = bisect.bisect_right(b["t"], t) - 1
    return (b["c"][i], t - b["t"][i]) if i >= 0 and t - b["t"][i] < 900 else (None, None)  # a bar that ended in the last 15 minutes, and how old it is
WIN = [("pre-market (09:00 UTC to the open)", None), ("60-30 min before close", (-60, -30)), ("30-10 min before close", (-30, -10)), ("last 10 min", (-10, 0)), ("0-5 min after close", (0, 5)), ("5+ min after close", (5, 1e9))]
RULES = ["leading side on Polymarket (paid 0.55+)", "side the outside price favours", "outside fair value beats price+fee by 5c+", "outside favours it AND paid 0.90 or less"]
rows, census, skipped = [], collections.defaultdict(lambda: [set(), 0, 0.0, 0.0, set(), set()]), collections.Counter()
for m in M:
    u, k = kind(m); day = m["end"][:10]; c = census[k]; c[0].add(day); c[1] += 1; c[4].add(m["fee"]); c[5].add(m["min"])
    if sorted(m["px"]) != ["0", "1"] or m["vol"] <= 0: continue
    try: tape = json.load(open(f"{OUT}/trades/{m['cond']}.json"))
    except Exception: skipped["no tape"] += 1; continue
    c[2] += sum(x[3] * x[4] for x in tape); c[3] += sum(x[4] for x in tape)
    if "close" not in k: continue
    sym = UND.get(u, u.upper()); b = bars.get(sym)
    if not b or not b["sd"] or day not in b["close"] or day not in b["prev"]: skipped["no outside price"] += 1; continue
    T = ts(day + f"T{HALF.get(day, 21):02d}:00:00"); op = ts(day + "T14:30:00"); final = b["close"][day]
    ref = float(re.sub(r"[^0-9.]", "", m["item"])) if "strike" in k else b["prev"][day]
    said = (final > ref) == (m["px"][0] == "1")  # does Yahoo's close give the same winner as the resolution?
    if not said: skipped["Yahoo close disagrees with resolution"] += 1
    for t, i, side, p, size in tape:
        if side != "BUY" or not 0 < p < 1: continue
        w = 0 if ts(day + "T09:00:00") <= t < op else next((j for j, (_, lim) in enumerate(WIN) if lim and lim[0] * 60 <= t - T < lim[1] * 60), None)
        if w is None: continue
        s_out, age = (final, 0) if t >= T else outside(sym, t)
        if s_out is None: fair = None
        elif t >= T: fair = 1.0 if s_out > ref else 0.0
        else: fair = 0.5 * (1 + math.erf(math.log(s_out / ref) / (b["sd"] * math.sqrt(max(T - max(t, op), 60) / 300)) / math.sqrt(2)))
        if fair is not None and i == 1: fair = 1 - fair
        fee = (m["fee"] or 0) * p * (1 - p); won = m["px"][i] == "1"
        rows.append((k, w, day, m["cond"], p, size, fee, won, fair, age))
print(f"closed markets in the sample: {len(M)} over {len({m['end'][:10] for m in M})} days; skipped: {dict(skipped)}")
print("\n1. Size by kind (dollars = price x shares from the trade tape; Gamma's 'volume' on these markets is shares)")
print(f"{'kind':<30}{'days':>5}{'mkts/day':>9}{'$ /day':>10}{'shares/day':>12}{'$ /mkt':>9}  fee rate, min order")
for k, c in sorted(census.items(), key=lambda x: -x[1][2]): print(f"{k:<30}{len(c[0]):>5}{c[1] / len(c[0]):>9.1f}{c[2] / len(c[0]):>10,.0f}{c[3] / len(c[0]):>12,.0f}{c[2] / c[1]:>9,.0f}  {sorted(x for x in c[4] if x is not None)}, {sorted(c[5])}")
print(f"\n2. Open books at {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(L['at']))} (one snapshot; for each market the dearer side's best ask)")
snap = collections.defaultdict(list)
for r in L["markets"]:
    bk = [b for b in r["books"] if b and b["asks"] and b["bids"]]
    if len(bk) < 2: snap[kind(r)[1]].append(None); continue
    b = max(bk, key=lambda b: min(float(a["price"]) for a in b["asks"])); ask = min(b["asks"], key=lambda a: float(a["price"])); bid = max(float(x["price"]) for x in b["bids"]); a = float(ask["price"])
    snap[kind(r)[1]].append((a - bid, a * float(ask["size"]), sum(float(x["price"]) * float(x["size"]) for x in b["asks"] if float(x["price"]) <= a + 0.03)))
for k, v in snap.items():
    ok = [x for x in v if x]
    if ok: print(f"{k:<30} open {len(v):>3}, two-sided {len(ok):>3}: median spread {S.median(x[0] for x in ok) * 100:.1f}c, median $ at best ask {S.median(x[1] for x in ok):,.0f}, median $ within 3c of it {S.median(x[2] for x in ok):,.0f}")
    else: print(f"{k:<30} open {len(v):>3}, none two-sided")
print("perpetual index against Yahoo's last regular-session price (shows the index keeps moving out of hours):", {k: (v["index"], v["yahoo_last"]) for k, v in L["perp"].items() if k in ("spx", "nvda", "tsla")})
print("\n3. Taker buys on resolved markets: cost, wins and result net of the fee (cents a share, weighted by shares)")
def table(sel, title):
    print(f"\n{title}\n{'window':<36}{'trades':>7}{'mkts':>6}{'days':>5}{'$ paid':>10}{'$/day':>8}{'paid':>7}{'won':>6}{'net c':>7} | {'day mean c':>10}{'days>0':>8}{'t':>6}")
    for w, (name, _) in enumerate(WIN):
        r = [x for x in sel if x[1] == w]
        if not r: print(f"{name:<36}{0:>7}"); continue
        sh = sum(x[5] for x in r); paid = sum(x[4] * x[5] for x in r); net = sum((x[7] - x[4] - x[6]) * x[5] for x in r); byday = collections.defaultdict(lambda: [0.0, 0.0])
        for x in r: byday[x[2]][0] += (x[7] - x[4] - x[6]) * x[5]; byday[x[2]][1] += x[5]
        d = [a / b * 100 for a, b in byday.values()]; t = S.mean(d) / (S.stdev(d) / len(d) ** .5) if len(d) > 2 and S.stdev(d) > 1e-6 else float("nan")
        print(f"{name:<36}{len(r):>7}{len({x[3] for x in r}):>6}{len(d):>5}{paid:>10,.0f}{paid / len(d):>8,.0f}{paid / sh:>7.3f}{sum(x[7] * x[5] for x in r) / sh:>6.0%}{net / sh * 100:>+7.1f} | {S.mean(d):>+10.1f}{sum(v > 0 for v in d):>5}/{len(d):<2}{t:>6.1f}")
for g in ("index close up/down", "share close up/down", "index close above strike", "share close above strike", "all"):
    R = [x for x in rows if g == "all" or x[0] == g]
    table([x for x in R if x[4] >= 0.55], f"== {g}: {RULES[0]}")
    table([x for x in R if x[8] is not None and x[8] > 0.5], f"== {g}: {RULES[1]}")
    table([x for x in R if x[8] is not None and x[8] - x[4] - x[6] >= 0.05], f"== {g}: {RULES[2]}")
    if g == "all":
        table([x for x in R if x[8] is not None and x[8] > 0.5 and x[4] <= 0.90], f"== {g}: {RULES[3]}")
        table([x for x in R if x[8] is not None and x[8] > 0.5 and x[9] <= 90], f"== {g}: {RULES[1]}, outside bar ended at most 90 seconds before the trade")
        table([x for x in R if x[8] is not None and x[8] - x[4] - x[6] >= 0.05 and x[9] <= 90], f"== {g}: {RULES[2]}, outside price at most 90 seconds old")
        table([x for x in R if x[8] is not None and x[8] >= 0.9 and x[4] <= 0.90], f"== {g}: outside fair value 0.90+ AND paid 0.90 or less")
print("\n4. Every taker buy by price paid, one vote a market (is any price band mispriced?): markets, days, paid, won, net c, t by day")
for w, (name, _) in enumerate(WIN[:4]):
    out = []
    for lo, hi in ((0.03, 0.2), (0.2, 0.45), (0.45, 0.55), (0.55, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 0.97), (0.97, 1)):
        mk = collections.defaultdict(lambda: [0.0, 0.0, 0.0, 0])
        for x in rows:
            if x[1] == w and lo <= x[4] < hi: c = mk[(x[2], x[3])]; c[0] += x[4] * x[5]; c[1] += x[5]; c[2] += (x[7] - x[4] - x[6]) * x[5]; c[3] = x[7]
        if len(mk) < 5: continue
        dd = collections.defaultdict(list)
        for (d, _), c in mk.items(): dd[d].append(c[2] / c[1] * 100)
        dm = [S.mean(v) for v in dd.values()]; t = S.mean(dm) / (S.stdev(dm) / len(dm) ** .5) if len(dm) > 2 and S.stdev(dm) > 1e-6 else float("nan")
        out.append(f"  {lo:.2f}-{hi:.2f}: {len(mk):>4} {len(dd):>3} {S.mean(c[0] / c[1] for c in mk.values()):.3f} {S.mean(c[3] for c in mk.values()):>4.0%} {S.mean(c[2] / c[1] for c in mk.values()) * 100:>+6.1f} {t:>5.1f}")
    print(name + "\n" + "\n".join(out))
print("\n5. A small account in the last 10 minutes: follow each taker buy of the outside-favoured side at 0.90 or less, up to a cap of dollars a market")
nd = len({x[2] for x in rows})
for cap in (50, 100, 250):
    mk = collections.defaultdict(lambda: [0.0, 0.0])
    for x in rows:
        if x[1] == 3 and x[8] is not None and x[8] > 0.5 and x[4] <= 0.90:
            c = mk[(x[2], x[3])]; take = min(x[4] * x[5], cap - c[0]); c[0] += max(take, 0); c[1] += max(take, 0) / x[4] * (x[7] - x[4] - x[6])
    dd = collections.defaultdict(float)
    for (d, _), c in mk.items(): dd[d] += c[1]
    print(f"cap ${cap}: {len(mk)} markets on {len(dd)} of {nd} days, ${sum(c[0] for c in mk.values()) / nd:,.0f} a day put on, net ${sum(dd.values()):,.0f} in all (${sum(dd.values()) / nd:,.1f} a day), worst day {min(dd.values()):+,.0f}, best {max(dd.values()):+,.0f}, days up {sum(v > 0 for v in dd.values())}")
json.dump(rows, open(OUT + "/taker_buys.json", "w"))
