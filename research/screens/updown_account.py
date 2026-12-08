"""Screen: one account's fills in 5-minute "Up or Down" markets, resting and taken. Usage: updown_account.py OUTDIR 0xWALLET [PAGES]

Writes OUTDIR/stats.json (lifetime totals), fills_all.jsonl, fills_taker.jsonl (1,000 fills a page, newest first; the taker
feed is read back to where the full feed ends) and markets.json (outcome, volume and fee schedule of each market traded).
Public endpoints only. The wallet is an argument and is not stored in this repository. updown_account_report.py reads the files."""
import sys, json, time, requests
OUT, U, PAGES = sys.argv[1], sys.argv[2].lower(), int(sys.argv[3]) if len(sys.argv) > 3 else 70
DATA, GAMMA = "https://data-api.polymarket.com/v2", "https://gamma-api.polymarket.com"
def get(url, params):
    for a in range(5):
        try:
            r = requests.get(url, params=params, headers={"User-Agent": "pmarb-scanner/0.1"}, timeout=40)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1.5 + a)
    return {}
json.dump(get(DATA + "/user-stats", {"user": U}).get("data", {}), open(f"{OUT}/stats.json", "w"))
def fills(taker_only, until):
    out, cursor = [], None
    for _ in range(PAGES if until is None else 10 * PAGES):
        j = get(DATA + "/trades", {"user": U, "taker_only": taker_only, "limit": 1000, **({"cursor": cursor} if cursor else {})})
        data = j.get("data") or []; out += data; cursor = (j.get("pagination") or {}).get("next_cursor")
        if not data or not cursor or (until is not None and data[-1]["timestamp"] < until): break
    return out
both = fills("false", None); took = fills("true", min(t["timestamp"] for t in both))
for name, rows in (("all", both), ("taker", took)):
    with open(f"{OUT}/fills_{name}.jsonl", "w") as f:
        for t in rows: f.write(json.dumps(t) + "\n")
slugs, markets = sorted({t["slug"] for t in both}), {}
for i in range(0, len(slugs), 40):  # closed markets are listed only when asked for
    for m in get(GAMMA + "/markets", [("slug", s) for s in slugs[i:i + 40]] + [("limit", 100), ("closed", "true")]) or []:
        markets[m["slug"]] = {k: m.get(k) for k in ("outcomePrices", "volumeNum", "feeSchedule", "closed")}
json.dump(markets, open(f"{OUT}/markets.json", "w"))
print(f"fills {len(both)}, of which taken at least {sum(t['timestamp'] >= both[-1]['timestamp'] for t in took)}; markets {len(slugs)}, resolved {len(markets)}")
