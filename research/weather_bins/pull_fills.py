"""Every fill of one account, with the fills it took marked. Usage: pull_fills.py WORKDIR ADDRESS

The trade feed returns only fills the account took unless takerOnly=false is passed. Writes WORKDIR/weather_acct/.
"""
import sys, json, time, requests
W, U = sys.argv[1] + "/weather_acct", sys.argv[2].lower()
import os; os.makedirs(W, exist_ok=True)
s = requests.Session(); s.headers["User-Agent"] = "pmarb-scanner/0.1"
def pull(name, extra, pages):
    out, cursor = [], None
    for i in range(pages):
        q = {"user": U, "limit": 500, **extra, **({"cursor": cursor} if cursor else {})}
        j = None
        for a in range(6):
            try:
                r = s.get("https://data-api.polymarket.com/v2/trades", params=q, timeout=60)
                if r.status_code == 200: j = r.json(); break
            except Exception: pass
            time.sleep(2 + 2 * a)
        if j is None: print(name, "gave up at page", i, flush=True); break
        data = j.get("data") or []
        keep = ("side","token_id","condition_id","size","price","timestamp","title","slug","event_slug","outcome","outcome_index","transaction_hash")
        out += [{k: t.get(k) for k in keep} for t in data]
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if i % 40 == 0: print(name, "page", i, len(out), flush=True)
        if not data or not cursor: break
    json.dump(out, open(f"{W}/{name}.json", "w")); print(name, "done", len(out), flush=True)
pull("taker", {}, 80)
pull("all", {"takerOnly": "false"}, 450)

from collections import Counter
A, K = json.load(open(f"{W}/all.json")), json.load(open(f"{W}/taker.json"))
key = lambda t: (t["transaction_hash"], t["token_id"], t["side"], round(t["price"], 4), round(t["size"], 4))
left = Counter(map(key, K))
for t in A:
    t["taker"] = left[key(t)] > 0
    left[key(t)] -= t["taker"]
json.dump(A, open(f"{W}/all_tagged.json", "w")); print("taker fills", sum(t["taker"] for t in A), "of", len(A))
