"""Idea 35, step 3: episodes, sizes, returns and the bar.
Usage: cross_venue_report.py BOOKS PAIRS [--settle SETTLE] [--slugs-out FILE] [--until EPOCH]

BOOKS is cross_venue_books.py's output, PAIRS every pair matched during the run. SETTLE is cross_venue_settle.py's
output for the pairs that would have made money; --slugs-out writes those pairs for it. Plan and bar:
research/cross_venue/PLAN.txt.

Directions: "US>PM" buys YES on Polymarket US at its ask and NO on polymarket.com against its YES bid; "PM>US" buys
YES on polymarket.com and NO on Polymarket US. A pair's tops cross in a direction when the NO venue's YES bid is above
the YES venue's ask. An episode is a run of tops reads crossed the same way; tops lines are written only on a change
(or every 5 minutes), so a run ends at the first line that no longer crosses, or 30 seconds after its last line when
the next line is later than a pair can go unread (330 seconds while a game is read every sweep, 700 seconds for pairs
read in rotation). Its money is the most any depth read inside it (from its start to 30 seconds after its end) could
lock after both venues' taker fees, at most $500 a leg.

A hedge pays $1 only if the two venues settle the same way. With SETTLE, a pair counts as "settled the same" when
YES on one venue plus NO on the other paid $1, "settled differently" otherwise (a wrong match or different rules,
not an arbitrage, so its money is dropped), and "not settled yet" when either venue has not settled.

Changed after the data were first read (2026-12-09 10:20 UTC), each making the bar harder to pass: a game counts as
before its start only until 30 minutes before the scheduled start (listed times drift); the settlement check; and a
depth read counts only when it locks at least 5 shares, polymarket.com's minimum order.
"""

import argparse
import gzip
import json
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone

sys.path.insert(0, __import__("os").path.dirname(__file__))
from cross_venue_books import locked  # noqa: E402

US_STD, US_PROMO, US_APP = 0.0695, 0.0695 * 0.3, 0.11
HOT_GAP, COLD_GAP, TAIL, YEAR, BUFFER = 330.0, 700.0, 30.0, 365 * 86400.0, 1800.0
MIN_SHARES = 5.0  # polymarket.com's minimum order on every market (orderMinSize)
PHASES = ("game before start", "game near or in play", "futures and other")


def gap_for(pair, t):
    hot = "start" in pair and pair["start"] - 12 * 3600 <= t <= pair["start"] + 5 * 3600
    return HOT_GAP if hot else COLD_GAP


def stamp(text):
    try:
        return datetime.fromisoformat((text or "").replace(" ", "T").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def money_back(pair, t):
    """Seconds from t until both legs pay: the later of the two venues' end dates (the plan), and for games also an
    estimate of 4 hours after the start."""
    ends = [x for x in (stamp(pair.get("us_end")), stamp(pair.get("pm_end"))) if x]
    plan = max(ends) - t if ends else YEAR
    soon = pair["start"] + 4 * 3600 - t if "start" in pair else plan
    return max(plan, 3600.0), max(soon, 3600.0)


def depth_value(row, pair, us_rate):
    pm_rate = pair["pm_fee"]
    return {"US>PM": locked(row["pB"], row["uA"], pm_rate, us_rate),  # YES on US, NO on polymarket.com
            "PM>US": locked(row["uB"], row["pA"], us_rate, pm_rate)}  # YES on polymarket.com, NO on US


def phase(pair, t):
    if "start" not in pair:
        return PHASES[2]
    return PHASES[0] if t < pair["start"] - BUFFER else PHASES[1]


def settled(settle, slug, direction):
    s = settle.get(slug)
    if not s or s.get("us") is None or s.get("pm") is None:
        return "not settled yet"
    pays = s["us"] + 1 - s["pm"] if direction == "US>PM" else s["pm"] + 1 - s["us"]
    return "settled the same" if abs(pays - 1) < 0.01 else "settled differently"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("books")
    ap.add_argument("pairs")
    ap.add_argument("--settle")
    ap.add_argument("--slugs-out")
    ap.add_argument("--until", type=float, default=float("inf"))
    args = ap.parse_args()
    pairs = {p["us_slug"]: p for p in json.load(open(args.pairs))}
    settle = json.load(open(args.settle)) if args.settle else {}
    tops, depth, wrong, first, last = defaultdict(list), [], 0, None, None
    with (gzip.open(args.books, "rt") if args.books.endswith(".gz") else open(args.books)) as f:
        for line in f:
            r = json.loads(line)
            if r["t"] > args.until:
                continue
            first, last = r["t"] if first is None else min(first, r["t"]), r["t"] if last is None else max(last, r["t"])
            pair = pairs.get(r["u"])
            if pair is None or str(r["m"]) != str(pair["pm_market"]):
                wrong += 1
                continue
            if abs(r.get("du", 0)) > 5:
                continue
            if r["k"] == "t":
                tops[r["u"]].append((r["t"], r["ub"], r["ua"], r["pb"], r["pa"]))
            else:
                depth.append(r)
    hours = (last - first) / 3600
    per_day = 24 / hours
    utc = lambda t: datetime.fromtimestamp(t, timezone.utc)  # noqa: E731
    out = [f"Window: {utc(first):%Y-%m-%d %H:%M} to {utc(last):%Y-%m-%d %H:%M} UTC, {hours:.1f} hours. "
           f"Pairs read: {len(tops)} of {len(pairs)}. Lines dropped because their pair was matched wrongly: {wrong}.",
           f"Depth reads: {len(depth)} ({sum(1 for d in depth if d['why'] == 'x')} on crossings, "
           f"{sum(1 for d in depth if d['why'] == 'c')} census). Money a day is the window's total times {per_day:.2f}."]

    episodes = []
    for slug, rows in tops.items():
        rows.sort()
        pair = pairs[slug]
        for direction, (bid_i, ask_i) in (("US>PM", (3, 2)), ("PM>US", (1, 4))):
            cur = None
            for row in rows:
                bid, ask = row[bid_i], row[ask_i]
                crossed = bid is not None and ask is not None and bid > ask
                gap = gap_for(pair, row[0])
                if cur and (not crossed or row[0] - cur["last"] > gap):
                    cur["end"] = row[0] if not crossed and row[0] - cur["last"] <= gap else cur["last"] + TAIL
                    episodes.append(cur)
                    cur = None
                if crossed:
                    if cur is None:
                        cur = {"u": slug, "dir": direction, "start": row[0], "last": row[0]}
                    cur["last"] = row[0]
            if cur:
                cur["end"] = cur["last"] + TAIL
                episodes.append(cur)
    by_pair = defaultdict(list)
    for e in episodes:
        by_pair[(e["u"], e["dir"])].append(e)

    census_paying = census_missed = 0
    for d in depth:
        pair = pairs[d["u"]]
        values = {rate: depth_value(d, pair, rate) for rate in (US_STD, US_PROMO, US_APP)}
        inside = False
        for direction in ("US>PM", "PM>US"):
            for e in by_pair.get((d["u"], direction), []):
                if e["start"] - 1 <= d["t"] <= e["end"] + TAIL:
                    inside, e["depth"] = True, e.get("depth", 0) + 1
                    for rate in (US_STD, US_PROMO, US_APP):
                        p, s = values[rate][direction]
                        if s >= MIN_SHARES and p > e.get(f"profit_{rate}", 0):
                            e[f"profit_{rate}"], e[f"shares_{rate}"], e[f"t_{rate}"] = p, s, d["t"]
                    break
        if d["why"] == "c" and any(p > 0 and s >= MIN_SHARES for p, s in values[US_STD].values()):
            census_paying += 1
            census_missed += not inside

    def paying(rate):
        rows = []
        for e in episodes:
            p = e.get(f"profit_{rate}", 0)
            if p <= 0:
                continue
            pair, shares = pairs[e["u"]], e[f"shares_{rate}"]
            plan_s, soon_s = money_back(pair, e[f"t_{rate}"])
            rows.append({**e, "profit": p, "shares": shares, "annual": p / shares * YEAR / plan_s,
                         "annual_soon": p / shares * YEAR / soon_s, "phase": phase(pair, e[f"t_{rate}"]),
                         "duration": e["end"] - e["start"], "settled": settled(settle, e["u"], e["dir"])})
        return rows

    out += ["", "Tops: crossing episodes before fees (one venue's YES bid above the other's ask)"]
    for name in PHASES:
        es = [e for e in episodes if phase(pairs[e["u"]], e["start"]) == name]
        if es:
            out.append(f"  {name:21} {len(es):6} episodes in {len({e['u'] for e in es}):4} pairs, median "
                       f"{statistics.median(e['end'] - e['start'] for e in es):6.0f} s, {sum(1 for e in es if e.get('depth'))} with a depth read")
    out.append(f"  Census reads that could lock money after standard fees: {census_paying}; outside any tops episode: {census_missed}.")

    std = paying(US_STD)
    if args.slugs_out:
        open(args.slugs_out, "w").write("\n".join(sorted({r["u"] for r in std})) + "\n")
    for rate, label in ((US_STD, "standard API fee 0.0695 (the bar)"), (US_PROMO, "API fee with the 70% rebate to 2026-12-31"),
                        (US_APP, "app fee 0.11")):
        rows = paying(rate)
        out += ["", f"Money, Polymarket US at the {label}"]
        for status in ("settled the same", "not settled yet", "settled differently"):
            part = [r for r in rows if r["settled"] == status]
            good = [r for r in part if r["annual"] >= 0.20]
            if not part:
                continue
            out.append(f"  {status:20} {len(part):4} episodes in {len({r['u'] for r in part}):3} pairs ${sum(r['profit'] for r in part) * per_day:9.2f} a day; "
                       f"at 20% a year or more {len(good):4} episodes ${sum(r['profit'] for r in good) * per_day:9.2f} a day")
            if status != "settled differently":
                for name in PHASES:
                    sub = [r for r in good if r["phase"] == name]
                    if sub:
                        out.append(f"      {name:21} {len(sub):4} episodes ${sum(r['profit'] for r in sub) * per_day:9.2f} a day, median "
                                   f"{statistics.median(r['duration'] for r in sub):6.0f} s, {statistics.median(r['shares'] for r in sub):7.1f} shares")

    bar_rows = [r for r in std if r["annual"] >= 0.20 and r["settled"] != "settled differently"]
    per_pair = defaultdict(float)
    for r in bar_rows:
        per_pair[r["u"]] += r["profit"]
    day = sum(per_pair.values()) * per_day
    top_share = max(per_pair.values()) / sum(per_pair.values()) if per_pair else 0
    median_dur = statistics.median(r["duration"] for r in bar_rows) if bar_rows else 0
    pre_day = sum(r["profit"] for r in bar_rows if r["phase"] != PHASES[1]) * per_day
    same_day = sum(r["profit"] for r in bar_rows if r["settled"] == "settled the same") * per_day
    checks = [("1. $5 a day or more", day >= 5, f"${day:.2f} a day (${same_day:.2f} of it settled the same)"),
              ("2. 10 or more pairs, none over half", len(per_pair) >= 10 and top_share <= 0.5, f"{len(per_pair)} pairs, largest {top_share:.0%}"),
              ("3. median episode 60 s or more", median_dur >= 60, f"{median_dur:.0f} s"),
              ("4. passes without games near or in play", pre_day >= 5, f"${pre_day:.2f} a day")]
    out += ["", "The bar (standard fees, 20% a year or more, pairs that did not settle differently)"]
    for name, ok, value in checks:
        out.append(f"  {name:42} {'yes' if ok else 'no ':3}  {value}")
    passed = all(ok for _, ok, _ in checks[:3])
    out.append(f"  Verdict: {'to backtest' if passed and checks[3][1] else 'waiting: needs a faster collector' if passed else 'dropped at the screen'}")

    def listing(title, rows, top=None):
        out.extend(["", title])
        by_pair = defaultdict(list)
        for r in rows:
            by_pair[r["u"]].append(r)
        for slug, rs in sorted(by_pair.items(), key=lambda kv: -sum(r["profit"] for r in kv[1]))[:top]:
            p, r = pairs[slug], max(rs, key=lambda r: r["profit"])
            out.append(f"  ${sum(x['profit'] for x in rs) * per_day:7.2f} a day {len(rs):2} ep {r['dir']} {r['shares']:6.1f} sh {r['annual'] * 100:6.0f}%/y "
                       f"{r['settled'][:15]:15} {r['phase'][:12]:12} | {slug[:44]:44} | {(p.get('us_title') or ' v '.join(p.get('us_names') or []))[:34]} "
                       f"= {p['pm_title'][:46]} / {p['pm_outcome'][:26]}")

    listing("Pairs carrying point 4 (outside play, standard fees, 20% a year or more): rules read by hand, see the report",
            [r for r in bar_rows if r["phase"] != PHASES[1]])
    listing("The 15 largest pairs near or in play (standard fees, 20% a year or more)", [r for r in bar_rows if r["phase"] == PHASES[1]], 15)

    out += ["", "Pairs by money (standard fees, 20% a year or more, every settlement status)"]
    totals = defaultdict(float)
    for r in std:
        if r["annual"] >= 0.20:
            totals[r["u"]] += r["profit"]
    for slug, value in sorted(totals.items(), key=lambda kv: -kv[1])[:30]:
        p = pairs[slug]
        status = settled(settle, slug, next(r["dir"] for r in std if r["u"] == slug))
        s = settle.get(slug, {})
        out.append(f"  ${value:8.2f} {status:19} US {s.get('us')} PM {s.get('pm')} | {slug[:42]:42} | {(p.get('us_title') or ' v '.join(p.get('us_names') or []))[:40]} "
                   f"= {p['pm_title'][:48]} / {p['pm_outcome'][:28]}")

    diffs = defaultdict(list)
    for slug, rows in tops.items():
        mids = [abs((r[1] + r[2]) / 2 - (r[3] + r[4]) / 2) for r in rows
                if None not in r[1:5] and r[2] - r[1] <= 0.05 and r[4] - r[3] <= 0.05]
        if mids:
            diffs["games" if "start" in pairs[slug] else PHASES[2]].append(statistics.median(mids))
    out += ["", "Mid prices: each pair's median gap between the two venues' mids, where both spreads are 5c or less"]
    for name, vals in diffs.items():
        vals.sort()
        out.append(f"  {name:18} {len(vals):5} pairs: median {statistics.median(vals) * 100:.2f}c, "
                   f"90th percentile {vals[int(0.9 * (len(vals) - 1))] * 100:.2f}c")
    print("\n".join(out))


if __name__ == "__main__":
    main()
