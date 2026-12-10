"""Screen report: Kalshi 15-minute crypto against Polymarket 15-minute Up or Down.
Usage: kalshi15_report.py OUTDIR settle [DAYS]   pull the settled windows of both venues into OUTDIR/settled.json
       kalshi15_report.py OUTDIR                 report on OUTDIR/books.jsonl (from kalshi15_books.py) and settled.json"""
import sys, json, time, calendar, statistics as st, requests
OUT = sys.argv[1]; K = "https://api.elections.kalshi.com/trade-api/v2"; G = "https://gamma-api.polymarket.com"
ASSETS = {"btc": "KXBTC15M", "eth": "KXETH15M"}; KFEE, PFEE = 0.07, 0.05
ts = lambda s: calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
def get(url, params):
    for a in range(5):
        try:
            r = requests.get(url, params=params, headers={"User-Agent": "research-screen/0.1"}, timeout=30)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(2 + 3 * a)
    return None
def settle(days):
    rows = []; since = time.time() - days * 86400
    for asset, series in ASSETS.items():
        ks = {}; cursor = None
        while True:
            j = get(K + "/markets", {"series_ticker": series, "status": "settled", "limit": 1000, **({"cursor": cursor} if cursor else {})}) or {}
            for m in j.get("markets") or []:
                ks[ts(m["close_time"]) - 900] = {"k_result": m.get("result"), "k_ref": m.get("floor_strike"), "k_final": float(m.get("expiration_value") or 0) or None, "k_volume": float(m.get("volume_fp") or 0), "k_oi": float(m.get("open_interest_fp") or 0)}
            cursor = j.get("cursor")
            if not cursor or not j.get("markets") or min(ks) < since: break
        starts = sorted(s for s in ks if s >= since)
        for i in range(0, len(starts), 20):
            for e in get(G + "/events", [("slug", f"{asset}-updown-15m-{s}") for s in starts[i:i + 20]] + [("limit", 50)]) or []:
                m = e["markets"][0]; px = json.loads(m.get("outcomePrices") or "[]"); md = e.get("eventMetadata") or {}; s = int(e["slug"].rsplit("-", 1)[1])
                if m.get("closed") and px and set(px) == {"0", "1"}:
                    rows.append({"asset": asset, "start": s, **ks[s], "pm_result": "yes" if px[0] == "1" else "no", "pm_ref": md.get("priceToBeat"), "pm_final": md.get("finalPrice"), "pm_volume": float(e.get("volume") or 0)})
            time.sleep(0.3)
        print(asset, "kalshi settled", len(starts), "matched", sum(r["asset"] == asset for r in rows), flush=True)
    json.dump(rows, open(OUT + "/settled.json", "w"))
if len(sys.argv) > 2 and sys.argv[2] == "settle": settle(float(sys.argv[3]) if len(sys.argv) > 3 else 3); sys.exit()

q = lambda xs, p: sorted(xs)[min(len(xs) - 1, int(p * len(xs)))] if xs else float("nan")
print("== settled windows: do the two venues agree? ==")
for asset in ASSETS:
    rows = [r for r in json.load(open(OUT + "/settled.json")) if r["asset"] == asset]
    if not rows: continue
    bad = [r for r in rows if r["k_result"] != r["pm_result"]]
    bps = lambda r, v: 1e4 * (r[v + "_final"] / r[v + "_ref"] - 1) if r.get(v + "_final") and r.get(v + "_ref") else None
    moves = [abs(bps(r, "k")) for r in rows if bps(r, "k") is not None]
    gap = [1e4 * abs(r["pm_ref"] / r["k_ref"] - 1) for r in rows if r.get("pm_ref") and r.get("k_ref")]
    print(f"{asset}: {len(rows)} windows over {(max(r['start'] for r in rows) - min(r['start'] for r in rows)) / 86400:.1f} days, disagree {len(bad)} = {100 * len(bad) / len(rows):.1f}%")
    print(f"  |window move| bps: median {st.median(moves):.1f}, 10% of windows under {q(moves, 0.1):.2f}, 5% under {q(moves, 0.05):.2f};  |Polymarket reference - Kalshi reference| bps: median {st.median(gap):.2f}, 90th {q(gap, 0.9):.2f}, max {max(gap):.2f}")
    print(f"  per window: Kalshi volume median {st.median(r['k_volume'] for r in rows):,.0f} contracts, open interest {st.median(r['k_oi'] for r in rows):,.0f}; Polymarket volume median ${st.median(r['pm_volume'] for r in rows):,.0f}")
    for r in bad: print(f"  disagree {time.strftime('%m-%d %H:%M', time.gmtime(r['start']))}: Kalshi {r['k_result']} move {bps(r, 'k') or float('nan'):+.2f} bps, Polymarket {r['pm_result']} move {bps(r, 'pm') or float('nan'):+.2f} bps")
    near = [r for r in rows if bps(r, "k") is not None and abs(bps(r, "k")) < 1]
    if near: print(f"  windows that ended within 1 bp of the Kalshi reference: {len(near)}, of which disagree {sum(r['k_result'] != r['pm_result'] for r in near)}")

print("\n== recorded books ==")
fee = lambda p, rate: rate * p * (1 - p)
for asset in ASSETS:
    rows = [r for r in map(json.loads, open(OUT + "/books.jsonl")) if r["asset"] == asset and r["k"] and r["pm"] and r["k"]["yes"] and r["k"]["no"] and all(r["pm"][s][b] for s in ("up", "down") for b in ("bids", "asks"))]
    if not rows: print(asset, "no rows"); continue
    out = []
    for r in rows:
        kyb, kyq = r["k"]["yes"][0]; knb, knq = r["k"]["no"][0]; kya, kna = 1 - knb, 1 - kyb      # buy Yes against the best No bid, and the reverse
        (pua, puq), (pda, pdq) = r["pm"]["up"]["asks"][0], r["pm"]["down"]["asks"][0]; pub = r["pm"]["up"]["bids"][0][0]
        a = pua + fee(pua, PFEE) + kna + fee(kna, KFEE); b = pda + fee(pda, PFEE) + kya + fee(kya, KFEE)   # Up here + No there; Down here + Yes there
        out.append({"t": r["t"], "start": r["start"], "left": (r["start"] + 900 - r["t"]) / 60, "a": a, "b": b, "size_a": min(puq, kyq), "size_b": min(pdq, knq),
                    "kmid": (kyb + kya) / 2, "pmid": (pub + pua) / 2, "kspread": kya - kyb, "pspread": pua - pub, "ksize": min(kyq, knq), "psize": min(puq, pdq)})
    secs = out[-1]["t"] - out[0]["t"]; step = st.median(y["t"] - x["t"] for x, y in zip(out, out[1:]))
    print(f"{asset}: {len(out)} ticks over {secs / 60:.1f} min ({len(set(o['start'] for o in out))} windows), one tick = {step:.1f} s")
    print(f"  Kalshi spread median {st.median(o['kspread'] for o in out):.3f}, top size median {st.median(o['ksize'] for o in out):,.0f}; Polymarket spread median {st.median(o['pspread'] for o in out):.3f}, top size median {st.median(o['psize'] for o in out):,.0f}")
    d = [o["pmid"] - o["kmid"] for o in out]
    print(f"  Polymarket mid - Kalshi mid: mean {st.mean(d):+.4f}, mean abs {st.mean(map(abs, d)):.4f}, 5th {q(d, 0.05):+.3f}, 95th {q(d, 0.95):+.3f}, min {min(d):+.3f}, max {max(d):+.3f}")
    best = [min(o["a"], o["b"]) for o in out]
    print(f"  cheaper pair after fees: median {st.median(best):.4f}, 5th {q(best, 0.05):.4f}, min {min(best):.4f}")
    for lim in (1.0, 0.99, 0.98):
        hit = [o for o in out if min(o["a"], o["b"]) < lim]; runs = []; n = 0
        for o in out:
            if min(o["a"], o["b"]) < lim: n += 1
            elif n: runs.append(n * step); n = 0
        if n: runs.append(n * step)
        size = [o["size_a"] if o["a"] <= o["b"] else o["size_b"] for o in hit]
        print(f"  under {lim:.2f}: {len(hit)} ticks = {100 * len(hit) / len(out):.1f}% of the time, {len(runs)} runs, run median {st.median(runs) if runs else 0:.0f} s max {max(runs, default=0):.0f} s, shares on both legs median {st.median(size) if size else 0:,.0f}; of these with over 3 min left {sum(o['left'] > 3 for o in hit)}")
    # the references differ by a little; the pair that pays nothing if the price ends between them is the one that looks cheap
    for s in sorted(set(o["start"] for o in out)):
        w = [o for o in out if o["start"] == s]; ref = next((r for r in reversed(rows) if r["start"] == s and r["k_strike"] and r["pm_ref"]), None)
        gap = 1e4 * (ref["pm_ref"] / ref["k_strike"] - 1) if ref else float("nan")
        print(f"  window {time.strftime('%H:%M', time.gmtime(s))}: {len(w)} ticks, Polymarket reference - Kalshi reference {gap:+.2f} bps (pair {'A' if gap > 0 else 'B'} loses both legs in between), mean mid difference {st.mean(o['pmid'] - o['kmid'] for o in w):+.4f}, "
              f"A (Up + Kalshi No) min {min(o['a'] for o in w):.3f} under 1.00 {100 * st.mean(o['a'] < 1 for o in w):.1f}%, B (Down + Kalshi Yes) min {min(o['b'] for o in w):.3f} under 1.00 {100 * st.mean(o['b'] < 1 for o in w):.1f}%")
    try: spot = [(s["t"], s[asset]) for s in map(json.loads, open(OUT + "/spot.jsonl")) if s.get(asset)]     # optional: Coinbase mid, to see how near the reference the cheap moments are
    except FileNotFoundError: spot = []
    if spot:
        near = lambda o: min(spot, key=lambda s: abs(s[0] - o["t"]))
        dist = lambda o: abs(1e4 * (near(o)[1] / o["kref"] - 1)) if o.get("kref") and abs(near(o)[0] - o["t"]) < 5 else None
        for o, r in zip(out, rows): o["kref"] = r["k_strike"]
        for name, sel in (("all ticks", out), ("ticks with a pair under 1.00", [o for o in out if min(o["a"], o["b"]) < 1]), ("ticks with a pair under 0.99", [o for o in out if min(o["a"], o["b"]) < 0.99])):
            d = [x for x in map(dist, sel) if x is not None]
            if d: print(f"  {name}: Coinbase spot within {st.median(d):.1f} bps of the Kalshi reference (median), {100 * st.mean(x < 3 for x in d):.0f}% within 3 bps; minutes left median {st.median(o['left'] for o in sel):.1f}")
    print("  |mid difference| by minutes left:  " + "  ".join(f"{lo}-{hi}: {st.mean(x):.3f} (95th {q(x, 0.95):.3f})" for lo, hi in ((12, 15), (9, 12), (6, 9), (3, 6), (1, 3), (0, 1)) if (x := [abs(o['pmid'] - o['kmid']) for o in out if lo <= o["left"] < hi])))
    print("  pair cost under 0.99 by minutes left: " + "  ".join(f"{lo}-{hi}: {100 * st.mean(min(o['a'], o['b']) < 0.99 for o in x):.1f}%" for lo, hi in ((12, 15), (9, 12), (6, 9), (3, 6), (1, 3), (0, 1)) if (x := [o for o in out if lo <= o["left"] < hi])))
