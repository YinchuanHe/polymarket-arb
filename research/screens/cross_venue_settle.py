"""Idea 35, step 4: how each venue settled the pairs that would have made money. Usage: cross_venue_settle.py PAIRS SLUGS OUT

SLUGS lists Polymarket US market slugs, one per line (cross_venue_report.py writes it). OUT gets a JSON object:
slug -> {"us": settlement of the US YES or null, "us_state": ..., "pm": settlement of the matched polymarket.com
outcome or null, "pm_state": ...}. A hedge of YES on one venue and NO on the other pays $1 only when the two agree.
Public endpoints; Polymarket US per-market calls are spaced 3 seconds apart (its limit is about 5 in 10 seconds).
"""

import json
import sys
import time

import requests

US = "https://gateway.polymarket.us/v1"
GAMMA = "https://gamma-api.polymarket.com/markets/{}"


def number(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def us_settlement(s, slug):
    m = s.get(f"{US}/market/slug/{slug}", timeout=20).json()
    m = m.get("market") or m
    status = m.get("status")
    prices = json.loads(m["outcomePrices"]) if isinstance(m.get("outcomePrices"), str) else m.get("outcomePrices") or []
    if status == "MARKET_STATUS_RESOLVED" and prices:
        return number(prices[0]), status
    time.sleep(3)
    b = s.get(f"{US}/markets/{slug}/bbo", timeout=20)
    px = (b.json().get("marketData") or {}).get("settlementPx") if b.status_code == 200 else None
    return (number(px["value"]) if px else None), status  # a settlement price set before the market resolves


def pm_settlement(s, market, token):
    m = s.get(GAMMA.format(market), timeout=20).json()
    ids, prices = json.loads(m.get("clobTokenIds") or "[]"), json.loads(m.get("outcomePrices") or "[]")
    state = m.get("umaResolutionStatus") or ("closed" if m.get("closed") else "open")
    if not m.get("closed") or token not in ids or len(prices) != len(ids):
        return None, state
    return number(prices[ids.index(token)]), state


def main(pairs_file, slugs_file, out_file):
    pairs = {p["us_slug"]: p for p in json.load(open(pairs_file))}
    slugs = [x for x in open(slugs_file).read().split() if x in pairs]
    s, out = requests.Session(), {}
    for i, slug in enumerate(slugs):
        p = pairs[slug]
        us, us_state = us_settlement(s, slug)
        pm, pm_state = pm_settlement(s, p["pm_market"], p["pm_token"])
        out[slug] = {"us": us, "us_state": us_state, "pm": pm, "pm_state": pm_state}
        print(f"{i + 1}/{len(slugs)} {slug} us {us} ({us_state}) pm {pm} ({pm_state})", flush=True)
        time.sleep(3)
    json.dump(out, open(out_file, "w"), indent=1)


if __name__ == "__main__":
    main(*sys.argv[1:4])
