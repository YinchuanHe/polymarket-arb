"""Screen: what do the small steady winners in a category trade? Usage: winners.py OUTDIR LEADERBOARD_JSON"""
import sys, json, time, re, collections, requests
from concurrent.futures import ThreadPoolExecutor
OUT, BOARD = sys.argv[1], sys.argv[2]; D = json.load(open(BOARD)); B, S = D["board"], D["stats"]
def get(params):
    for a in range(5):
        try:
            r = requests.get("https://data-api.polymarket.com/v2/trades", params=params, headers={"User-Agent": "pmarb-scanner/0.1"}, timeout=60)
            if r.status_code == 200: return r.json().get("data") or []
        except Exception: pass
        time.sleep(1 + 2 * a)
    return []
steady = lambda x: x and (x.get("trade_pnl") or 0) > 2000 and (x.get("trade_count") or 0) >= 2000 and x["volume_usdc"] / x["trade_count"] < 50 and x["trade_pnl"] / x["volume_usdc"] >= 0.02
family = lambda slug: re.sub(r"(-\d[\w-]*)$|-(january|february|march|april|may|june|july|august|september|october|november|december).*$", "", slug or "")
out = {}
for cat in ("culture", "tech", "crypto", "economics", "finance", "politics"):
    users = [r["user_id"] for r in B.get(cat, []) if steady(S.get(r["user_id"]))][:25]
    def one(u):
        allf = get({"user": u, "limit": 500, "takerOnly": "false"}); took = get({"user": u, "limit": 500})
        return u, allf, len(took)
    fam, per, maker = collections.Counter(), collections.defaultdict(set), []
    with ThreadPoolExecutor(6) as ex:
        for u, allf, ntook in ex.map(one, users):
            if not allf: continue
            span = (allf[0]["timestamp"] - allf[-1]["timestamp"]) / 86400
            tk = sum(1 for t in get({"user": u, "limit": 500}) if t["timestamp"] >= allf[-1]["timestamp"]) if ntook else 0
            maker.append(1 - min(1, tk / len(allf)))
            for t in allf: f = family(t.get("event_slug")); fam[f] += t["size"] * t["price"]; per[f].add(u)
    out[cat] = {"accounts": len(users), "maker_share_median": sorted(maker)[len(maker) // 2] if maker else None, "families": [(f, round(v), len(per[f])) for f, v in fam.most_common(12)]}
    print(cat, out[cat]["accounts"], "accounts; median share of fills resting:", out[cat]["maker_share_median"]); [print(f"     ${v:>9,}  {n:>2} accounts  {f}") for f, v, n in out[cat]["families"]]
json.dump(out, open(OUT + "/winners.json", "w"))
