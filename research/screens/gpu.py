"""Screen: December GPU rental-price markets valued from the days already printed. Usage: gpu.py OUTDIR
Model: the rest of the month's mean = the last 7 days' mean x a ratio drawn from history (mean of the next n days / mean of
the 7 days before, for every past day in Ornn's public three months). It is a screen: three months is little history."""
import sys, json, re, time, requests
OUT = sys.argv[1]; s = requests.Session(); s.headers["User-Agent"] = "pmarb-scanner/0.1"; res = {}
for gpu in ("H200", "B200", "B300"):
    data = s.get(f"https://data.ornn.com/api/public-index/gpu/{gpu}/index-history", timeout=40).json()["data"]
    day = {d["timestamp"][:10]: d["index_value"] for d in data}; ds = sorted(day); v = [day[d] for d in ds]
    dec = [day[d] for d in ds if d.startswith("2026-12")]; n = 31 - len(dec); last7 = sum(v[-7:]) / 7
    ratios = [sum(v[i:i + n]) / n / (sum(v[i - 7:i]) / 7) for i in range(7, len(v) - n + 1)]
    means = sorted((sum(dec) + n * last7 * r) / 31 for r in ratios)
    e = s.get("https://gamma-api.polymarket.com/events", params={"slug": f"{gpu.lower()}-average-rental-price-in-december-2026"}, timeout=40).json()[0]
    rows = []
    for m in e["markets"]:
        k = re.search(r"[\d.]+", (m.get("groupItemTitle") or "").replace("$", "")); bid, ask = m.get("bestBid"), m.get("bestAsk")
        if not k or bid is None or ask is None: continue
        k = float(k.group()); fair = sum(x > k for x in means) / len(means); fee = float((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0.0
        buy_yes = fair - ask - fee * ask * (1 - ask); buy_no = (1 - fair) - (1 - bid) - fee * bid * (1 - bid)
        rows.append({"k": k, "bid": bid, "ask": ask, "fair": round(fair, 3), "edge": round(max(buy_yes, buy_no), 3), "side": "YES" if buy_yes > buy_no else "NO", "v24": float(m.get("volume24hr") or 0), "fee": fee})
    rows.sort(key=lambda r: r["k"]); res[gpu] = {"days": len(v), "december_days": len(dec), "december_so_far": round(sum(dec) / max(len(dec), 1), 3), "last7": round(last7, 3), "daily_change_sd": round((sum((v[i] / v[i - 1] - 1) ** 2 for i in range(1, len(v))) / (len(v) - 1)) ** .5, 4), "windows": len(ratios), "mean_range": (round(means[0], 2), round(means[len(means) // 2], 2), round(means[-1], 2)), "rows": rows}
    r = res[gpu]; print(f"{gpu}: {r['days']} daily values; December so far ({r['december_days']} days) {r['december_so_far']}, last 7 days {r['last7']}; daily change sd {r['daily_change_sd']:.1%}; modelled month mean {r['mean_range']} from {r['windows']} overlapping windows")
    for x in rows: print(f"     above {x['k']:>6}: bid {x['bid']:.3f} ask {x['ask']:.3f}  model {x['fair']:.3f}  best side {x['side']} {x['edge']:+.3f} after fee {x['fee']}   24h ${x['v24']:,.0f}")
json.dump(res, open(OUT + "/gpu.json", "w"))
