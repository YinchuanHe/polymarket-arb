"""Screen: on one coin, "reach X by D2" can never be worth less than "close above X on D1" when D1 is inside the window. Usage: consistency.py OUTDIR (run from the pipeline checkout)"""
import sys, json, time
from pmarb.api import Api
from pmarb.strategy import TakerConfig
from pmarb.taker import OptionMarkets
OUT = sys.argv[1]; api = Api(); m = OptionMarkets(api, TakerConfig()); m.discover()
T = list(m.books.values()); print("targets", len(T), {k: sum(t.kind == k for t in T) for k in {t.kind for t in T}}, flush=True)
books = api.books([x for t in T for x in (t.yes_token, t.no_token) if x]); now = time.time(); rows = []
ask = lambda tok: (books.get(tok) or {}).get("asks") or []
for a in T:
    if a.kind != "above" or a.end <= now: continue
    for b in T:
        if b.asset != a.asset or b.kind == "above" or b.strike != a.strike or not (b.start <= now and b.end >= a.end): continue
        up = b.kind == "up"   # "reach X": touching from below. "dip to X" is the mirror: NO-above against dip.
        leg1, leg2 = ask(b.yes_token), ask(a.no_token if up else a.yes_token)
        if not leg1 or not leg2: continue
        cost = leg1[0][0] + leg2[0][0]
        fee = b.fee_rate * leg1[0][0] * (1 - leg1[0][0]) + a.fee_rate * leg2[0][0] * (1 - leg2[0][0])
        rows.append({"asset": a.asset, "strike": a.strike, "close": a.slug, "touch": b.slug, "kind": b.kind, "cost": round(cost, 4), "fee": round(fee, 4), "size": min(leg1[0][1], leg2[0][1])})
json.dump(rows, open(OUT + "/consistency.json", "w"))
arb = [r for r in rows if r["cost"] + r["fee"] < 1]
print("pairs", len(rows), "cost+fee below 1:", len(arb), "| cheapest", sorted((round(r["cost"] + r["fee"], 3), r["size"], r["close"][:40], r["touch"][:40]) for r in rows)[:6], flush=True)
