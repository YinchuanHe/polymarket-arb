"""Screen (idea 26): GPU rental monthly markets against the GPU perpetuals on the same Ornn index.
Usage: gpu_perp.py OUTDIR      Public endpoints only. Writes OUTDIR/gpu_perp.json (everything fetched) and prints the report.

Monthly market "above K" pays $1 if the mean of the month's daily Ornn values, rounded to the cent, is above K (no fee at present).
The perpetual never settles; it pays funding every hour, about (mark - index) / index per day on these three markets."""
import sys, json, re, time, calendar, statistics as S, requests
OUT = sys.argv[1]; s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
P, G, C, O = "https://api.perpetuals.polymarket.com/v1/info", "https://gamma-api.polymarket.com", "https://clob.polymarket.com", "https://data.ornn.com/api/public-index/gpu/"
GPUS = {"H100": "H100 SXM", "H200": "H200", "B200": "B200", "B300": "B300"}   # market name -> Ornn public name
MONTHS = [("december-2026", "2026-12"), ("january-2027", "2027-01")]
HOUR = 3600 * 1000


def get(url, params=None, post=None):
    for a in range(4):
        try:
            r = s.post(url, json=post, timeout=40) if post is not None else s.get(url, params=params, timeout=40)
            if r.status_code == 200: time.sleep(.25); return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None


def pages(path, iid, extra, now, hours=24 * 21):
    """The API returns 96 hours a request; walk back three weeks (the GPU perpetuals were listed on 2026-11-27)."""
    rows, end = [], now
    while end > now - hours * HOUR:
        rows += (get(P + path, {"instrument_id": iid, "start_timestamp": end - 96 * HOUR, "end_timestamp": end, **extra}) or {}).get("data") or []
        end -= 96 * HOUR
    return rows


# ---- fetch -------------------------------------------------------------------------------------------------------------
now = int(time.time() * 1000); raw = {"fetched_ms": now, "perp": {}, "index": {}, "monthly": {}}
tick = {t["symbol"][:-4]: t for t in get(P + "/tickers") or []}; inst = {i["base_asset"]: i for i in get(P + "/instruments") or []}
vol = {m["symbol"][:-4]: float(m["volume"]) for m in (get(P + "/markets") or {}).get("markets") or []}
for g, name in GPUS.items():
    day = {d["timestamp"][:10]: d["index_value"] for d in (get(O + name + "/index-history") or {}).get("data") or []}
    raw["index"][g] = day
    if g in tick:
        iid = tick[g]["instrument_id"]
        raw["perp"][g] = {"ticker": tick[g], "volume_24h": vol.get(g), "fees": inst[g]["fee_override"]["tiers"][0], "max_leverage": inst[g]["max_leverage"], "book": get(P + "/book", {"instrument_id": iid}),
                          "funding": sorted({(int(x["timestamp"]), float(x["funding_rate"])) for x in pages("/funding", iid, {}, now)}),
                          "klines": sorted({(int(k[0]), float(k[4])) for k in pages("/klines", iid, {"interval": "1h"}, now)})}
    for slug, ym in MONTHS:
        ev = (get(G + "/events", {"slug": f"{g.lower()}-average-rental-price-in-{slug}"}) or [None])[0]
        if not ev: continue
        ms = [m for m in ev["markets"] if not m.get("closed") and re.search(r"[\d.]+", m.get("groupItemTitle") or "")]
        books = {b["asset_id"]: b for b in get(C + "/books", post=[{"token_id": json.loads(m["clobTokenIds"])[0]} for m in ms]) or []}
        rows = []
        for m in ms:
            b = books.get(json.loads(m["clobTokenIds"])[0]) or {}
            bids = sorted(((float(x["price"]), float(x["size"])) for x in b.get("bids") or []), reverse=True); asks = sorted((float(x["price"]), float(x["size"])) for x in b.get("asks") or [])
            fee = float((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0.0
            rows.append({"k": float(re.search(r"[\d.]+", m["groupItemTitle"].replace("$", "")).group()), "bid": bids[0] if bids else None, "ask": asks[0] if asks else None, "fee_rate": fee,
                         "v24": float(m.get("volume24hr") or 0), "volume": float(m.get("volumeNum") or 0), "reward_per_day": sum(float(r.get("rewardsDailyRate") or 0) for r in m.get("clobRewards") or [])})
        raw["monthly"][f"{g} {ym}"] = {"volume": float(ev.get("volume") or 0), "v24": float(ev.get("volume24hr") or 0), "rows": sorted(rows, key=lambda r: r["k"])}
json.dump(raw, open(OUT + "/gpu_perp.json", "w"))

# ---- 1. the perpetuals -----------------------------------------------------------------------------------------------
print(f"fetched {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(now / 1000))}\n\n1. GPU perpetuals (there is no H200 perpetual). Funding is hourly; negative = shorts pay longs.")
perp = {}
for g, p in raw["perp"].items():
    t = p["ticker"]; mark, idx = float(t["mark_price"]), float(t["index_price"]); f = [x[1] for x in p["funding"]]; book = p["book"] or {}
    depth = lambda side, pct: sum(float(px) * float(q) for px, q in book.get(side) or [] if abs(float(px) / mark - 1) <= pct)
    bb, ba = float(book["bids"][0][0]), float(book["asks"][0][0])
    v = [raw["index"][g][d] for d in sorted(raw["index"][g])]; sd = S.pstdev(v[i] / v[i - 1] - 1 for i in range(1, len(v)))
    by_day = {}                                                   # funding summed by UTC-5 day, to show how much of the mean is a few days
    for ts, fr in p["funding"]: by_day.setdefault(time.strftime("%m-%d", time.gmtime(ts / 1000 - 5 * 3600)), []).append(fr)
    worst = sorted((sum(x), d) for d, x in by_day.items() if len(x) == 24); k0, k1 = p["klines"][0][1], p["klines"][-1][1]
    perp[g] = {"mark": mark, "index": idx, "premium": mark / idx - 1, "funding_day": float(t["funding_rate"]) * 24}
    print(f"   {g}: mark {mark:.3f} index {idx:.3f} premium {mark / idx - 1:+.2%}; funding now {float(t['funding_rate']) * 24:+.3%}/day ({float(t['funding_rate']) * 8760:+.0%}/yr); "
          f"history {len(f)} hours: mean {S.mean(f) * 24:+.3%}/day ({S.mean(f) * 8760:+.0%}/yr), last 72h {S.mean(f[-72:]) * 24:+.3%}/day, hours negative {sum(x < 0 for x in f) / len(f):.0%}")
    print(f"      open interest {float(t['open_interest']):,.0f} units = ${float(t['open_interest']) * mark:,.0f} ({t['long_count']} long / {t['short_count']} short accounts); 24h volume ${p['volume_24h']:,.0f}; "
          f"book {bb:.3f}/{ba:.3f} (spread {(ba - bb) / mark:.2%}); within 0.5% of mark: bids ${depth('bids', .005):,.0f} asks ${depth('asks', .005):,.0f}; taker fee {float(p['fees']['taker_fee_rate']):.3%}, max leverage {p['max_leverage']}x")
    print(f"      funding now is {float(t['funding_rate']) * 24 / (mark / idx - 1):.2f} x the premium a day, so the mark is the index expected about a day ahead, not a month ahead; index daily change sd {sd:.1%} (public 90 days)")
    print(f"      since listing ({len(f) / 24:.1f} days): a long was paid {-sum(f):+.1%} funding and the last trade went {k0:.3f} -> {k1:.3f} ({k1 / k0 - 1:+.1%}), long total {k1 / k0 - 1 - sum(f):+.1%}; "
          f"median day's funding {S.median(x[0] for x in worst):+.2%}, extreme days {worst[0][1]} {worst[0][0]:+.2%} and {worst[-1][1]} {worst[-1][0]:+.2%}")

# ---- 2. the monthly markets ---------------------------------------------------------------------------------------------
print("\n2. Monthly markets. 'needs' = what the days not yet printed must average for the bin to pay (mean rounded to the cent must exceed K).")
out = {}
for key, ev in raw["monthly"].items():
    g, ym = key.split(); day = raw["index"][g]; ds = sorted(day); last = day[ds[-1]]; got = [day[d] for d in ds if d.startswith(ym)]
    n_all = calendar.monthrange(int(ym[:4]), int(ym[5:]))[1]; n = n_all - len(got); rows = [r for r in ev["rows"] if r["bid"] and r["ask"]]
    v = [day[d] for d in ds]; ratios = sorted(S.mean(v[i + 1:i + 1 + n]) / v[i] for i in range(len(v) - n))   # mean of the next n days / today's value, from the public 90 days
    mid = [(r["k"], (r["bid"][0] + r["ask"][0]) / 2) for r in rows]
    # implied mean: integrate the survival curve between the listed strikes; the tails beyond the first and last strike are cut off
    mean = mid[0][0] + sum((k2 - k1) * (p1 + p2) / 2 for (k1, p1), (k2, p2) in zip(mid, mid[1:]))
    q = lambda p: next((k1 + (k2 - k1) * (p1 - p) / (p1 - p2) for (k1, p1), (k2, p2) in zip(mid, mid[1:]) if p1 >= p > p2), None)
    rest = (mean * n_all - sum(got)) / n; pp = perp.get(g)
    out[key] = {"days_printed": len(got), "so_far": S.mean(got) if got else None, "last": last, "implied_mean": mean, "implied_rest": rest}
    print(f"\n   {key}: {len(got)} of {n_all} days printed" + (f", mean so far {S.mean(got):.3f}" if got else "") + f"; last index value {last} ({ds[-1]}); event volume ${ev['volume']:,.0f}, 24h ${ev['v24']:,.0f}")
    print(f"      market-implied month mean {mean:.2f} (median {q(.5) or float('nan'):.2f}, quartiles {q(.75) or float('nan'):.2f}-{q(.25) or float('nan'):.2f}) -> the {n} unprinted days must average {rest:.2f} = {rest / last - 1:+.1%} against the last value"
          + (f"; perpetual mark {pp['mark']:.3f} = {pp['mark'] / last - 1:+.1%}" if pp else "; no perpetual"))
    print(f"      in the public 90 days the mean of the next {n} days was {ratios[0] - 1:+.1%} .. {ratios[len(ratios) // 2] - 1:+.1%} .. {ratios[-1] - 1:+.1%} (min, median, max of {len(ratios)} overlapping windows) against the day's value")
    for r in rows:
        need = ((r["k"] + .005) * n_all - sum(got)) / n; chg = need / last - 1; fee = lambda p: r["fee_rate"] * p * (1 - p)
        beyond = "ABOVE history max" if chg > ratios[-1] - 1 else "BELOW history min" if chg < ratios[0] - 1 else ""
        print(f"        above {r['k']:>5}: bid {r['bid'][0]:.3f} x{r['bid'][1]:>7,.0f}  ask {r['ask'][0]:.3f} x{r['ask'][1]:>7,.0f}  fee/share {fee(r['ask'][0]):.4f}  needs {need:6.2f} ({chg:+6.1%})  24h ${r['v24']:>8,.0f}  maker reward ${r['reward_per_day']:.0f}/day  {beyond}")
        r.update(need=need, need_change=chg, beyond=beyond)
    crossed = [(lo["k"], hi["k"]) for lo, hi in zip(rows, rows[1:]) if hi["bid"][0] > lo["ask"][0]]   # a higher strike bid above a lower strike's ask would be free money
    sure = [r for r in rows if r["need"] <= 0]; far = [r for r in rows if r["beyond"]]                # the index cannot go below zero; it has no upper bound
    print(f"      strikes out of order (free money): {crossed or 'none'}; bins already certain by arithmetic: {[r['k'] for r in sure] or 'none'}; maker rewards on the event ${sum(r['reward_per_day'] for r in rows):,.0f}/day")
    best = max(far, key=lambda r: (1 - r["ask"][0]) if r["beyond"][0] == "B" else r["bid"][0], default=None)
    if best: side, px, size = ("YES", best["ask"][0], best["ask"][1]) if best["beyond"][0] == "B" else ("NO", 1 - best["bid"][0], best["bid"][1]); print(f"      widest price on a bin outside the 90-day range: buy {side} above {best['k']} at {px:.3f} x{size:,.0f} pays {1 / px - 1:+.1%} unless the unprinted days average {best['need_change']:+.1%} from here (90 days is about three separate windows: a guide, not a bound)")
    out[key]["rows"] = rows
json.dump({"perp": perp, "monthly": out}, open(OUT + "/gpu_perp_summary.json", "w"))

# ---- 3. do they agree -----------------------------------------------------------------------------------------------------
print("\n3. Perpetual against monthly market, same index. Daily drift read from the perpetual = its premium (funding per day), held flat for the days left.")
for key, o in out.items():
    g, ym = key.split(); pp = perp.get(g)
    if not pp: continue
    day = raw["index"][g]; n_all = calendar.monthrange(int(ym[:4]), int(ym[5:]))[1]; ds = sorted(day); got = [day[d] for d in ds if d.startswith(ym)]
    ahead = (time.mktime(time.strptime(ym + "-01", "%Y-%m-%d")) - time.mktime(time.strptime(ds[-1], "%Y-%m-%d"))) / 86400 if not got else 0   # days from the last print to the month's first day
    path = [pp["index"] * (1 + pp["premium"]) ** (ahead + j) for j in range(1, n_all - len(got) + 1)]
    flat, drift = (sum(got) + pp["index"] * (n_all - len(got))) / n_all, (sum(got) + sum(path)) / n_all
    print(f"   {key}: monthly market implies month mean {o['implied_mean']:.2f}; index flat from here gives {flat:.2f}; perpetual's drift ({pp['premium']:+.2%}/day) extrapolated gives {drift:.2f}")
