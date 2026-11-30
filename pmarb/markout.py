"""Maker markouts from the public trade tape: after a fill, does the price move for or against the maker?

    python -m pmarb.markout --per-tier 50 --days 3

A taker buys YES at p from a maker. If the YES midpoint is r some time later, the
maker who sold made p - r per share (and r - p when the taker sold). That splits
into the spread earned at the fill (p against the midpoint just before it) minus
how far the midpoint then moved against the maker. Summed over a market it is the
profit pool shared by everyone resting orders there. Makers pay no fee, so it is
net of fees, but it leaves out liquidity rewards. It ignores queue position: it
says where resting orders make money in aggregate, not how much one account gets.

Two reference prices are reported because each is wrong in a known direction.
The midpoint is meaningless when one side of the book is empty, which flatters
makers. The last traded price sits on the bid or the ask, which costs makers up
to half a spread. Trust a result only when both agree. Fills outside 5c-95c are
left out, and so are markets where much of the flow trades far from the midpoint.
"""

from __future__ import annotations

import argparse
import json
import random
import time
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .api import Api

HORIZONS = {"5m": 300, "1h": 3600, "6h": 21600}
PRICE_BAND = (0.05, 0.95)  # tails are excluded: a tick there is a huge share of the cash traded
OFF_MID = 0.05  # a fill this far from the midpoint means a stale or one-sided book
MAX_OFF_MID_SHARE = 0.10  # markets with more of their flow off-mid than this are dropped
SMALL_CAP = 20.0  # dollars per fill for the "small quoter" view
TIERS = [("250k+", 250_000), ("50-250k", 50_000), ("10-50k", 10_000), ("2-10k", 2_000)]


def normalize(trades: list[dict]) -> list[tuple[int, float, int, float, float]]:
    """(ts, YES price, taker direction in YES terms, shares, cash) sorted oldest first."""
    rows = []
    for t in trades:
        price, size = float(t["price"]), float(t["size"])
        buy = t["side"] == "BUY"
        if t.get("outcome_index") == 0:
            rows.append((int(t["timestamp"]), price, 1 if buy else -1, size, size * price))
        else:  # buying NO at q is selling YES at 1 - q
            rows.append((int(t["timestamp"]), 1.0 - price, -1 if buy else 1, size, size * price))
    rows.sort(key=lambda r: r[0])
    return rows


def size_bucket(cash: float) -> str:
    return "<$20" if cash < 20 else "$20-200" if cash < 200 else "$200-2k" if cash < 2000 else "$2k+"


def trade_markouts(rows, mids: list[tuple[int, float]], end_ts: int, horizons: dict[str, int] = HORIZONS) -> list[dict]:
    """Per taker fill: cash, spread the maker earned at the fill, and maker P&L at each horizon.

    Reference prices are the per-minute YES midpoints. A horizon that has not
    finished, or has no midpoint yet, is None.
    """
    times = [t for t, _ in mids]
    tape_times = [r[0] for r in rows]
    out = []
    for ts, price, direction, shares, cash in rows:
        before = bisect_right(times, ts - 1) - 1
        if before < 0 or not PRICE_BAND[0] <= price <= PRICE_BAND[1]:
            continue
        mid = mids[before][1]
        rec = {"cash": cash, "spread": shares * direction * (price - mid), "off_mid": abs(price - mid) > OFF_MID, "pnl": {}, "tape": {}}
        for name, h in horizons.items():
            if ts + h > end_ts:
                rec["pnl"][name] = rec["tape"][name] = None
                continue
            rec["pnl"][name] = shares * direction * (price - mids[bisect_right(times, ts + h) - 1][1])
            rec["tape"][name] = shares * direction * (price - rows[bisect_right(tape_times, ts + h) - 1][1])
        out.append(rec)
    return out


def summarise(fills: list[dict], horizons: dict[str, int] = HORIZONS) -> dict:
    cash = sum(f["cash"] for f in fills)
    out = {
        "n": len(fills),
        "cash": round(cash, 2),
        "spread": round(sum(f["spread"] for f in fills), 4),
        "off_mid_share": round(sum(f["cash"] for f in fills if f["off_mid"]) / cash, 4) if cash else 0.0,
    }
    for name in horizons:
        done = [f for f in fills if f["pnl"][name] is not None]
        out[name] = {
            "n": len(done),
            "cash": round(sum(f["cash"] for f in done), 2),
            "maker_pnl": round(sum(f["pnl"][name] for f in done), 4),
            "maker_pnl_tape": round(sum(f["tape"][name] for f in done), 4),
            # A small quoter takes at most SMALL_CAP of each taker trade, so big
            # informed trades weigh no more than small ones.
            "small_cash": round(sum(min(f["cash"], SMALL_CAP) for f in done), 2),
            "small_pnl": round(sum(f["pnl"][name] * _share(f) for f in done), 4),
            "small_pnl_tape": round(sum(f["tape"][name] * _share(f) for f in done), 4),
        }
    return out


def _share(fill: dict) -> float:
    return min(1.0, SMALL_CAP / fill["cash"]) if fill["cash"] > 0 else 0.0


def tier_of(vol: float) -> str | None:
    for name, floor in TIERS:
        if vol >= floor:
            return name
    return None


def spread_bucket(spread: float) -> str:
    return "<=1c" if spread <= 0.0101 else "1-3c" if spread <= 0.0301 else ">3c"


def sample_markets(api: Api, per_tier: int, pool: int, seed: int) -> list[dict]:
    tiers = defaultdict(list)
    for m in api.top_markets(pool):
        tier = tier_of(float(m.get("volume24hr") or 0))
        if tier and m.get("conditionId") and m.get("acceptingOrders"):
            tiers[tier].append(m)
    rng = random.Random(seed)
    picked = []
    for name, _ in TIERS:
        group = tiers[name]
        picked += rng.sample(group, min(per_tier, len(group)))
    return picked


def analyse(api: Api, markets: list[dict], days: float, max_pages: int) -> list[dict]:
    now = int(time.time())
    since = now - int(days * 86400)
    out = []
    for i, m in enumerate(markets, 1):
        try:
            trades = api.taker_trades(m["conditionId"], since, max_pages)
            mids = api.mid_history(json.loads(m["clobTokenIds"])[0], since - 3600, now)
        except Exception as e:
            print(f"  skip {m.get('slug')}: {e}", flush=True)
            continue
        fills = trade_markouts(normalize(trades), mids, now)
        by_size = defaultdict(list)
        for f in fills:
            by_size[size_bucket(f["cash"])].append(f)
        vol = float(m.get("volume24hr") or 0)
        spread = float(m.get("spread") or 0)
        out.append(
            {
                "slug": m.get("slug"),
                "question": m.get("question"),
                "category": (m.get("feeType") or "no_fee").replace("_fees", ""),
                "fee_rate": (m.get("feeSchedule") or {}).get("rate", 0) if m.get("feesEnabled") else 0,
                "tier": tier_of(vol),
                "volume24hr": round(vol),
                "spread": spread,
                "spread_bucket": spread_bucket(spread),
                "truncated": len(trades) >= max_pages * 1000,
                "markout": summarise(fills),
                "by_size": {k: summarise(v) for k, v in by_size.items()},
            }
        )
        if i % 25 == 0:
            print(f"  {i}/{len(markets)} markets", flush=True)
    return out


def reliable(r: dict) -> bool:
    return r["markout"]["n"] > 0 and r["markout"]["off_mid_share"] <= MAX_OFF_MID_SHARE


def table(results: list[dict], key: str, horizon: str) -> list[tuple]:
    groups = defaultdict(lambda: {"markets": 0, "wins": 0, "cash": 0.0, "pnl": 0.0, "tape": 0.0, "all_cash": 0.0, "spread": 0.0, "s_cash": 0.0, "s_pnl": 0.0, "s_tape": 0.0})
    for r in results:
        cells = r["by_size"].items() if key == "size" else [(r[key], r["markout"])]
        for name, mo in cells:
            if mo[horizon]["n"] == 0:
                continue
            g = groups[name]
            g["markets"] += 1
            g["wins"] += mo[horizon]["maker_pnl"] > 0 and mo[horizon]["maker_pnl_tape"] > 0
            g["cash"] += mo[horizon]["cash"]
            g["pnl"] += mo[horizon]["maker_pnl"]
            g["tape"] += mo[horizon]["maker_pnl_tape"]
            g["s_cash"] += mo[horizon]["small_cash"]
            g["s_pnl"] += mo[horizon]["small_pnl"]
            g["s_tape"] += mo[horizon]["small_pnl_tape"]
            g["all_cash"] += mo["cash"]
            g["spread"] += mo["spread"]
    rows = []
    for k, g in groups.items():
        cash = g["cash"] or 1.0
        small = g["s_cash"] or 1.0
        rows.append((k, g["markets"], g["wins"], g["cash"], g["spread"] / (g["all_cash"] or 1.0), g["pnl"] / cash, g["tape"] / cash,
                     g["s_cash"], g["s_pnl"] / small, g["s_tape"] / small))
    return sorted(rows, key=lambda r: min(r[8], r[9]), reverse=True)


def report(results: list[dict], days: float, horizons=("1h",)) -> str:
    kept = [r for r in results if reliable(r)]
    lines = [
        f"Maker markout over the last {days:g} days: {len(kept)} markets kept of {len(results)} sampled "
        f"({len(results) - len(kept)} dropped for one-sided books or no fills)",
        "spread = earned at the fill; edge = maker P&L after the price moves, against the midpoint and against the last trade.",
        "All as % of taker cash traded. maker+ = markets where makers won on both measures.",
        f"small = the same edge for a quoter who takes at most ${SMALL_CAP:g} of each taker trade (assumes it is first in the queue).",
    ]
    for key in ("category", "tier", "spread_bucket", "size"):
        for horizon in horizons:
            lines.append(f"\nby {key}, horizon {horizon}")
            lines.append(f"  {'group':<20}{'mkts':>5}{'maker+':>7}{'flow $':>13}{'spread':>8}{'edge mid':>10}{'edge tape':>10}{'small $':>11}{'small mid':>10}{'small tape':>11}")
            for name, n, wins, cash, spread, edge, tape, s_cash, s_edge, s_tape in table(kept, key, horizon):
                lines.append(f"  {str(name):<20}{n:>5}{wins:>7}{cash:>13,.0f}{spread:>8.2%}{edge:>10.2%}{tape:>10.2%}{s_cash:>11,.0f}{s_edge:>10.2%}{s_tape:>11.2%}")
    return "\n".join(lines)


def main() -> None:
    p = argparse.ArgumentParser(description="Maker markout study on the public trade tape")
    p.add_argument("--per-tier", type=int, default=50, help="markets sampled per volume tier")
    p.add_argument("--pool", type=int, default=2000, help="how many top-volume markets to sample from")
    p.add_argument("--days", type=float, default=3)
    p.add_argument("--max-pages", type=int, default=3, help="trade pages (1000 each) per market")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--out", default="data")
    args = p.parse_args()

    api = Api()
    markets = sample_markets(api, args.per_tier, args.pool, args.seed)
    print(f"sampled {len(markets)} markets", flush=True)
    results = analyse(api, markets, args.days, args.max_pages)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"markout-{datetime.now(timezone.utc):%Y%m%dT%H%M}.jsonl"
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results))
    print(report(results, args.days))
    print(f"saved -> {path}")


if __name__ == "__main__":
    main()
