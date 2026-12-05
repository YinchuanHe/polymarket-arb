"""Read-only strategy discovery scanner.

    python -m pmarb.discovery                 # one pass, print a summary
    python -m pmarb.discovery --loop 60       # repeat every 60 seconds

Every pass appends to data/scans-YYYYMMDD.jsonl. Nothing here places orders.
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from .api import Api, token_ids
from .arb import taker_fee_fn, walk_sets

# Gamma's bestBid/bestAsk lag the live book, so the prefilter is deliberately loose.
PREFILTER_SLACK = 0.03


def tradable(m: dict) -> bool:
    return bool(
        m.get("active")
        and not m.get("closed")
        and m.get("acceptingOrders")
        and m.get("enableOrderBook")
        and token_ids(m)
    )


def num(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def neg_risk_candidates(events: list[dict]) -> list[dict]:
    """negRisk events whose quoted prices are close enough to an arbitrage to fetch books."""
    out = []
    for e in events:
        if not e.get("negRisk"):
            continue
        open_markets = [m for m in e.get("markets", []) if not m.get("closed")]
        live = [m for m in open_markets if tradable(m)]
        if len(live) < 2:
            continue
        bid_sum = sum(num(m.get("bestBid")) for m in live)
        asks = [num(m.get("bestAsk"), 1.0) or 1.0 for m in live]
        if bid_sum > 1 - PREFILTER_SLACK or sum(asks) < 1 + PREFILTER_SLACK:
            # A YES set only pays if every outcome is still in play: a market that
            # already closed, stopped trading or has a resolution proposed may be the winner.
            settled = any(m.get("closed") or m.get("umaResolutionStatuses") not in (None, "", "[]", []) for m in e.get("markets", []))
            complete = len(live) == len(e.get("markets", [])) and not settled and not e.get("negRiskAugmented")
            out.append({"event": e, "live": live, "yes_set_safe": complete})
    return out


def evaluate_event(cand: dict, books: dict) -> list[dict]:
    """Depth-aware check of the two set trades on one negRisk event."""
    e, live = cand["event"], cand["live"]
    yes_asks, no_asks, fees, sizes = [], [], [], []
    for m in live:
        yes, no = token_ids(m)
        yes_asks.append(books.get(yes, {}).get("asks", []))
        no_asks.append(books.get(no, {}).get("asks", []))
        fees.append(taker_fee_fn(m.get("feeSchedule"), bool(m.get("feesEnabled"))))
        sizes.append(num(m.get("orderMinSize"), 5.0))

    k = len(live)
    base = {
        "event_id": e.get("id"),
        "slug": e.get("slug"),
        "title": e.get("title"),
        "legs": k,
        "min_order_size": max(sizes),
        "end_date": e.get("endDate"),
    }
    found = []

    # One NO share on each of k mutually exclusive outcomes: at most one loses, so
    # the set pays at least k-1 whatever happens. Safe on any subset of outcomes.
    fill = walk_sets(no_asks, k - 1, fees)
    found.append({**base, "kind": "neg_no_set", "payoff_per_set": k - 1, "safe": True, **_fill(fill)})

    # One YES share on every outcome pays exactly 1, but only if the listed
    # outcomes are exhaustive. Augmented events can add outcomes later.
    fill = walk_sets(yes_asks, 1.0, fees)
    found.append(
        {**base, "kind": "neg_yes_set", "payoff_per_set": 1.0, "safe": cand["yes_set_safe"], **_fill(fill)}
    )
    return found


def _fill(f) -> dict:
    return {
        "first_edge": round(f.first_edge, 5),
        "sets": round(f.sets, 2),
        "cost": round(f.cost, 2),
        "fees": round(f.fees, 4),
        "profit": round(f.profit, 4),
        "roi": round(f.roi, 5),
    }


def maker_watchlist(events: list[dict], min_spread=0.03, min_vol=1000.0, top=40) -> list[dict]:
    """Wide-spread markets with real volume: where resting limit orders could earn the spread."""
    rows = []
    for e in events:
        for m in e.get("markets", []):
            if not tradable(m):
                continue
            bid, ask = num(m.get("bestBid")), num(m.get("bestAsk"))
            vol = num(m.get("volume24hr"))
            mid = (bid + ask) / 2
            if bid < 0.05 or ask > 0.95 or ask <= bid or not 0.10 <= mid <= 0.90:
                continue
            spread = ask - bid
            if spread < min_spread or vol < min_vol:
                continue
            sched = m.get("feeSchedule") or {}
            rows.append(
                {
                    "question": m.get("question"),
                    "slug": m.get("slug"),
                    "bid": bid,
                    "ask": ask,
                    "spread": round(spread, 4),
                    "volume24hr": round(vol),
                    "liquidity": round(num(m.get("liquidityNum"))),
                    "fee_rate": sched.get("rate", 0) if m.get("feesEnabled") else 0,
                    "rewards_max_spread": m.get("rewardsMaxSpread"),
                    "rewards_min_size": m.get("rewardsMinSize"),
                    "end_date": m.get("endDate"),
                    "score": round(spread * vol, 1),
                }
            )
    return sorted(rows, key=lambda r: r["score"], reverse=True)[:top]


def scan_once(api: Api) -> dict:
    t0 = time.time()
    events = list(api.active_events())
    cands = neg_risk_candidates(events)
    tokens = [t for c in cands for m in c["live"] for t in token_ids(m)]
    books = api.books(tokens)
    checks = [row for c in cands for row in evaluate_event(c, books)]
    return {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "elapsed_s": round(time.time() - t0, 1),
        "events": len(events),
        "markets": sum(len(e.get("markets", [])) for e in events),
        "neg_risk_events": sum(1 for e in events if e.get("negRisk")),
        "candidates": len(cands),
        "opportunities": [r for r in checks if r["profit"] > 0 and r["safe"]],
        "unsafe_flags": [r for r in checks if r["profit"] > 0 and not r["safe"]],
        "near_misses": sorted(
            (r for r in checks if r["profit"] <= 0 and r["first_edge"] > float("-inf")),
            key=lambda r: r["first_edge"],
            reverse=True,
        )[:15],
        "maker_watchlist": maker_watchlist(events),
    }


def save(result: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"scans-{result['ts'][:10].replace('-', '')}.jsonl"
    with path.open("a") as f:
        f.write(json.dumps(result, ensure_ascii=False) + "\n")
    return path


def report(r: dict) -> str:
    lines = [
        f"[{r['ts']}] {r['events']} events / {r['markets']} markets / "
        f"{r['neg_risk_events']} negRisk, {r['candidates']} checked against live books ({r['elapsed_s']}s)",
        f"Arbitrage after fees: {len(r['opportunities'])} "
        f"(plus {len(r['unsafe_flags'])} YES sets that only look cheap because an outcome is missing or already settled)",
    ]
    for o in sorted(r["opportunities"], key=lambda o: o["profit"], reverse=True):
        lines.append(
            f"  {o['kind']:<12} profit ${o['profit']:.2f} on ${o['cost']:.2f} ({o['roi']:.2%}), "
            f"{o['sets']} sets x {o['legs']} legs, edge/set {o['first_edge']:.4f}  {o['slug']}"
        )
    lines.append("Closest misses (edge per set at top of book, after fees):")
    for o in r["near_misses"][:8]:
        lines.append(f"  {o['kind']:<12} {o['first_edge']:+.4f}  {o['legs']} legs  {o['slug']}")
    lines.append("Maker watchlist (wide spread x 24h volume):")
    for w in r["maker_watchlist"][:12]:
        lines.append(
            f"  spread {w['spread']:.3f}  bid {w['bid']:.3f} ask {w['ask']:.3f}  vol24h ${w['volume24hr']:,}  "
            f"fee {w['fee_rate']}  {str(w['question'])[:70]}"
        )
    return "\n".join(lines)


def main() -> None:
    p = argparse.ArgumentParser(description="Read-only Polymarket opportunity scanner")
    p.add_argument("--loop", type=float, default=0, help="repeat every N seconds")
    p.add_argument("--out", default="data", help="directory for JSONL logs")
    args = p.parse_args()
    api = Api()
    while True:
        try:
            result = scan_once(api)
            path = save(result, Path(args.out))
            print(report(result))
            print(f"saved -> {path}", flush=True)
        except Exception as e:  # keep a long-running loop alive through API hiccups
            if not args.loop:
                raise
            print(f"scan failed: {e}", flush=True)
        if not args.loop:
            return
        time.sleep(args.loop)


if __name__ == "__main__":
    main()
