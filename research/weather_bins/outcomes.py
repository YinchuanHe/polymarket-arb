"""How each market in WORKDIR/weather_acct/all_tagged.json resolved. Usage: outcomes.py WORKDIR"""
import json, sys, time, requests
W = sys.argv[1] + "/weather_acct"
slugs = sorted({t["slug"] for t in json.load(open(f"{W}/all_tagged.json"))}); out = {}
s = requests.Session(); s.headers["User-Agent"] = "pmarb-scanner/0.1"
for i in range(0, len(slugs), 40):
    for closed in ("true", "false"):
        for a in range(4):
            try:
                r = s.get("https://gamma-api.polymarket.com/markets", params=[("slug", x) for x in slugs[i:i + 40]] + [("closed", closed), ("limit", 100)], timeout=40)
                if r.status_code == 200:
                    for m in r.json():
                        out[m["conditionId"]] = {"slug": m["slug"], "closed": m.get("closed"), "prices": m.get("outcomePrices")}
                    break
            except Exception:
                pass
            time.sleep(1 + a)
json.dump(out, open(f"{W}/outcomes.json", "w")); print("markets", len(out))
