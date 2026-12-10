"""Screen: who buys the winner after a 5-minute market ends, and how concentrated are they?
Usage: after_end_buyers.py N [SLUG]   (the N most recently ended markets of SLUG, default btc-updown-5m)

For each market: every fill stamped after its end, from the public feed with resting fills included. A resting buy
of the winning side at 0.99 or more is someone's bid being hit by a holder who sells instead of waiting to redeem.
Wallets are counted, never printed. Public endpoints only."""
import collections
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

N, SLUG = int(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "btc-updown-5m"
GAMMA, DATA = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com/v2"


def get(url, params):
    for a in range(5):
        try:
            r = requests.get(url, params=params, headers={"User-Agent": "pmarb-scanner/0.1"}, timeout=40)
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
        time.sleep(1 + a)
    return None


def one(start):
    ev = get(GAMMA + "/events", {"slug": f"{SLUG}-{start}"})
    try:
        m = ev[0]["markets"][0]
        prices = json.loads(m["outcomePrices"])
        if not m.get("closed") or sorted(prices) != ["0", "1"]:
            return None
    except Exception:
        return None
    end, rows = start + 300, {}
    for taker_only in ("false", "true"):
        out, cursor = [], None
        for _ in range(30):
            j = get(DATA + "/trades", {"condition": m["conditionId"], "limit": 1000, "takerOnly": taker_only, **({"cursor": cursor} if cursor else {})})
            data = (j or {}).get("data") or []
            out += [t for t in data if t["timestamp"] >= end]
            cursor = ((j or {}).get("pagination") or {}).get("next_cursor")
            if not data or data[-1]["timestamp"] < end or not cursor:  # newest first: stop once before the end
                break
        rows[taker_only] = out
    key = lambda t: (t["transaction_hash"], t["token_id"], t["side"], round(t["price"], 4), round(t["size"], 4), t["proxy_wallet"])  # noqa: E731
    took = collections.Counter(key(t) for t in rows["true"])
    rested = []
    for t in rows["false"]:
        if took[key(t)] > 0:
            took[key(t)] -= 1
        else:
            rested.append(t)
    return {"start": start, "win": prices.index("1"), "rested": rested, "taken": rows["true"], "end": end}


last = (int(time.time()) // 300 - 3) * 300
with ThreadPoolExecutor(6) as ex:
    markets = [m for m in ex.map(one, [last - 300 * i for i in range(N)]) if m]
days = N * 300 / 86400
by, usd, late, n_mk, wrong = collections.Counter(), 0.0, collections.Counter(), 0, 0.0
level, sizes = collections.defaultdict(lambda: [0.0, 0.0, 0]), []
for m in markets:
    hit = [t for t in m["rested"] if t["side"] == "BUY" and t["outcome_index"] == m["win"] and t["price"] >= 0.99]
    n_mk += bool(hit)
    for t in hit:
        by[t["proxy_wallet"]] += t["price"] * t["size"]
        usd += t["price"] * t["size"]
        lv = level["0.99" if t["price"] < 0.9905 else "0.991 to 0.998" if t["price"] < 0.9985 else "0.999"]
        lv[0] += t["price"] * t["size"]; lv[1] += (1 - t["price"]) * t["size"]; lv[2] += 1
        sizes.append(t["price"] * t["size"])
        gap = t["timestamp"] - m["end"]
        late["0 to 10 s" if gap < 10 else "10 to 30 s" if gap < 30 else "30 to 120 s" if gap < 120 else "later"] += t["price"] * t["size"]
    wrong += sum(t["price"] * t["size"] for t in m["rested"] if t["side"] == "BUY" and t["outcome_index"] != m["win"] and t["price"] >= 0.90)
top = [v for _, v in by.most_common()]
print(f"{len(markets)} resolved {SLUG} markets, the last {days * 24:.1f} hours")
print(f"resting buys of the winner at 0.99 or more after the end: ${usd:,.0f} in {n_mk} markets (${usd / days:,.0f} a day)")
for name, (d, g, n) in sorted(level.items()):
    print(f"  at {name:<15} ${d:>9,.0f}  {n:>5} fills  1 minus price on those shares ${g:>7,.2f} (${g / days:,.0f} a day)")
print(f"a fill is ${sorted(sizes)[len(sizes) // 2]:,.0f} at the median; all levels together pay ${sum(v[1] for v in level.values()) / days:,.0f} a day before the 0.3% or so of ends that go the other way")
print(f"when: {dict((k, round(v)) for k, v in late.items())}")
print(f"wallets on the buying side: {len(top)}; the largest took {top[0] / usd:.0%}, the largest three {sum(top[:3]) / usd:.0%}, the largest ten {sum(top[:10]) / usd:.0%}" if top else "no such fills")
print(f"resting buys at 0.90 or more of the side that lost, after the end: ${wrong:,.0f}")
