import sys, json, statistics as S
d = json.load(open(sys.argv[1] + "/perps.json")); T = {t["symbol"]: t for t in d["tickers"]}
rows = []
for sym, f in d["funding"].items():
    if len(f) < 48: continue
    r = [x[1] for x in f]; t = T[sym]; n = len(r); m = sum(r) / n; sd = S.pstdev(r)
    week = r[-168:]; half = n // 2
    oi = float(t["open_interest"]) * float(t["mark_price"])
    rows.append((m * 24 * 365, sym, n, sum(x > 0 for x in r) / n, sum(r[:half]) / half * 8760, sum(r[half:]) / (n - half) * 8760, sum(week) / len(week) * 8760, m / (sd / n ** .5) if sd else 0, oi, t.get("long_count"), t.get("short_count")))
rows.sort()
print(f"perpetual markets with 48+ hours of funding: {len(rows)}; total open interest ${sum(r[8] for r in rows):,.0f}")
print("annualised mean funding (longs pay shorts when positive). The floor from the fixed interest leg is about +11% a year (crypto) or +5.5% (others).")
print(f"{'market':<14}{'hours':>6}{'mean/yr':>9}{'hours>0':>9}{'1st half':>10}{'2nd half':>10}{'last week':>10}{'t':>7}{'open interest $':>17}{'longs':>7}{'shorts':>7}")
for r in rows[:8] + [None] + rows[-12:]:
    if r is None: print("   ..."); continue
    print(f"{r[1]:<14}{r[2]:>6}{r[0]:>+9.1%}{r[3]:>9.0%}{r[4]:>+10.1%}{r[5]:>+10.1%}{r[6]:>+10.1%}{r[7]:>7.1f}{r[8]:>17,.0f}{str(r[9]):>7}{str(r[10]):>7}")
med = S.median(r[0] for r in rows); print(f"median across markets {med:+.1%}; markets above +20% a year: {sum(r[0] > .2 for r in rows)}; below -20%: {sum(r[0] < -.2 for r in rows)}")
