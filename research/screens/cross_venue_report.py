"""Idea 35, step 3: episodes, sizes, returns and the bar. Usage: cross_venue_report.py BOOKS PAIRS [EXCLUDE]

BOOKS is cross_venue_books.py's output, PAIRS the final pairs.json, EXCLUDE an optional file of US market slugs
dropped after reading their rules (one per line). Plan and bar: research/cross_venue/PLAN.txt.

Directions: "US>PM" buys YES on Polymarket US at its ask and NO on polymarket.com against its YES bid; "PM>US" buys
YES on polymarket.com and NO on Polymarket US. A pair's tops cross in a direction when the NO venue's YES bid is above
the YES venue's ask. An episode is a run of tops reads crossed the same way; tops lines are written only on a change
(or every 5 minutes), so a run ends at the first line that no longer crosses, or 30 seconds after its last line when
the next line is later than a pair can go unread (330 seconds while a game is read every sweep, 700 seconds for pairs
read in rotation). Its money is the most any depth read inside it (from its start to 30
seconds after its end) could lock after both venues' taker fees, at most $500 a leg.
"""

import json
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone

sys.path.insert(0, __import__("os").path.dirname(__file__))
from cross_venue_books import locked  # noqa: E402

US_STD, US_PROMO, US_APP = 0.0695, 0.0695 * 0.3, 0.11
HOT_GAP, COLD_GAP, TAIL, YEAR = 330.0, 700.0, 30.0, 365 * 86400.0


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
    a = locked(row["pB"], row["uA"], pm_rate, us_rate)  # YES on US, NO on polymarket.com
    b = locked(row["uB"], row["pA"], us_rate, pm_rate)  # YES on polymarket.com, NO on US
    return {"US>PM": a, "PM>US": b}


def phase(pair, t):
    if "start" not in pair:
        return "futures and other"
    return "game in play" if t >= pair["start"] else "game before start"


def main(books, pairs_file, exclude_file=None):
    pairs = {p["us_slug"]: p for p in json.load(open(pairs_file))}
    excluded = set(open(exclude_file).read().split()) if exclude_file else set()
    tops, depth, wrong = defaultdict(list), [], 0
    first = last = None
    with open(books) as f:
        for line in f:
            r = json.loads(line)
            pair = pairs.get(r["u"])
            if pair is None or str(r["m"]) != str(pair["pm_market"]) or r["u"] in excluded:
                wrong += 1
                continue
            first, last = r["t"] if first is None else min(first, r["t"]), r["t"] if last is None else max(last, r["t"])
            if abs(r.get("du", 0)) > 5:
                continue
            if r["k"] == "t":
                tops[r["u"]].append((r["t"], r["ub"], r["ua"], r["pb"], r["pa"]))
            else:
                depth.append(r)
    hours = (last - first) / 3600
    utc = lambda t: datetime.fromtimestamp(t, timezone.utc)  # noqa: E731
    out = [f"Window: {utc(first):%Y-%m-%d %H:%M} to {utc(last):%Y-%m-%d %H:%M} UTC, "
           f"{hours:.1f} hours. Pairs read: {len(tops)} of {len(pairs)}. Lines dropped (pair changed or excluded): {wrong}.",
           f"Depth reads: {len(depth)} ({sum(1 for d in depth if d['why'] == 'x')} on crossings, "
           f"{sum(1 for d in depth if d['why'] == 'c')} census)."]

    # Episodes from the tops
    episodes = []
    for slug, rows in tops.items():
        rows.sort()
        pair = pairs[slug]
        for direction, (bid_i, ask_i) in (("US>PM", (3, 2)), ("PM>US", (1, 4))):
            cur = None
            for i, row in enumerate(rows):
                bid, ask = row[bid_i], row[ask_i]
                crossed = bid is not None and ask is not None and bid > ask
                gap = gap_for(pair, row[0])
                if cur and (not crossed or row[0] - cur["last"] > gap):
                    cur["end"] = row[0] if not crossed and row[0] - cur["last"] <= gap else cur["last"] + TAIL
                    episodes.append(cur)
                    cur = None
                if crossed:
                    if cur is None:
                        cur = {"u": slug, "dir": direction, "start": row[0], "last": row[0], "gap": bid - ask, "reads": 0}
                    cur["last"], cur["gap"], cur["reads"] = row[0], max(cur["gap"], bid - ask), cur["reads"] + 1
            if cur:
                cur["end"] = cur["last"] + TAIL
                episodes.append(cur)
    by_pair = defaultdict(list)
    for e in episodes:
        by_pair[(e["u"], e["dir"])].append(e)

    # Money from the depth reads
    census_paying = census_missed = 0
    for d in depth:
        pair = pairs[d["u"]]
        values = {rate: depth_value(d, pair, rate) for rate in (US_STD, US_PROMO, US_APP)}
        d["values"] = values
        inside = False
        for direction in ("US>PM", "PM>US"):
            profit, shares = values[US_STD][direction]
            for e in by_pair.get((d["u"], direction), []):
                if e["start"] - 1 <= d["t"] <= e["end"] + TAIL:
                    inside, e["depth"] = True, e.get("depth", 0) + 1
                    for rate in (US_STD, US_PROMO, US_APP):
                        p, s = values[rate][direction]
                        key = f"profit_{rate}"
                        if p > e.get(key, 0):
                            e[key], e[f"shares_{rate}"], e[f"t_{rate}"] = p, s, d["t"]
                    break
        if d["why"] == "c" and max(values[US_STD]["US>PM"][0], values[US_STD]["PM>US"][0]) > 0:
            census_paying += 1
            census_missed += not inside

    def qualifying(rate):
        rows = []
        for e in episodes:
            p = e.get(f"profit_{rate}", 0)
            if p <= 0:
                continue
            pair, shares = pairs[e["u"]], e[f"shares_{rate}"]
            capital = shares * 1.0  # one dollar a share across both legs, before fees
            plan_s, soon_s = money_back(pair, e[f"t_{rate}"])
            rows.append({**e, "profit": p, "shares": shares, "annual": p / capital * YEAR / plan_s,
                         "annual_soon": p / capital * YEAR / soon_s, "phase": phase(pair, e[f"t_{rate}"]),
                         "duration": e["end"] - e["start"]})
        return rows

    out.append("")
    out.append("Tops: crossing episodes before fees (one venue's YES bid above the other's ask)")
    for name in ("game before start", "game in play", "futures and other"):
        es = [e for e in episodes if phase(pairs[e["u"]], e["start"]) == name]
        if es:
            durs = sorted(e["end"] - e["start"] for e in es)
            out.append(f"  {name:18} {len(es):6} episodes in {len({e['u'] for e in es}):4} pairs, median {statistics.median(durs):6.0f} s, "
                       f"{sum(1 for e in es if e.get('depth'))} with a depth read")
    out.append(f"  Census reads that could lock money after standard fees: {census_paying}; "
               f"outside any tops episode (missed by the tops): {census_missed}.")

    for rate, label in ((US_STD, "standard API fee 0.0695 (the bar)"), (US_PROMO, "API fee with the 70% rebate to 2026-12-31"),
                        (US_APP, "app fee 0.11")):
        rows = qualifying(rate)
        good = [r for r in rows if r["annual"] >= 0.20]
        total, good_total = sum(r["profit"] for r in rows), sum(r["profit"] for r in good)
        out.append("")
        out.append(f"Money, Polymarket US at the {label}")
        out.append(f"  Episodes that could lock money: {len(rows)} in {len({r['u'] for r in rows})} pairs, ${total:.2f} "
                   f"(${total * 24 / hours:.2f} a day).")
        out.append(f"  Of them at 20% a year or more to the later end date: {len(good)} in {len({r['u'] for r in good})} pairs, "
                   f"${good_total:.2f} (${good_total * 24 / hours:.2f} a day).")
        soon = [r for r in rows if r["annual_soon"] >= 0.20]
        out.append(f"  At 20% a year or more counting games as paid 4 hours after the start: {len(soon)}, "
                   f"${sum(r['profit'] for r in soon) * 24 / hours:.2f} a day.")
        for name in ("game before start", "game in play", "futures and other"):
            part = [r for r in good if r["phase"] == name]
            if part:
                out.append(f"    {name:18} {len(part):5} episodes, ${sum(r['profit'] for r in part) * 24 / hours:8.2f} a day, "
                           f"median {statistics.median(r['duration'] for r in part):5.0f} s, median {statistics.median(r['shares'] for r in part):7.1f} shares")
        if rate == US_STD:
            bar_rows = good
    out.append("")
    per_pair = defaultdict(float)
    for r in bar_rows:
        per_pair[r["u"]] += r["profit"]
    day = sum(per_pair.values()) * 24 / hours
    top_share = max(per_pair.values()) / sum(per_pair.values()) if per_pair else 0
    median_dur = statistics.median(r["duration"] for r in bar_rows) if bar_rows else 0
    pre = [r for r in bar_rows if r["phase"] != "game in play"]
    pre_day = sum(r["profit"] for r in pre) * 24 / hours
    checks = [("1. $5 a day or more", day >= 5, f"${day:.2f} a day"),
              ("2. 10 or more pairs, none over half", len(per_pair) >= 10 and top_share <= 0.5, f"{len(per_pair)} pairs, largest {top_share:.0%}"),
              ("3. median episode 60 s or more", median_dur >= 60, f"{median_dur:.0f} s"),
              ("4. passes without games in play", pre_day >= 5, f"${pre_day:.2f} a day before starts and in futures")]
    out.append("The bar (standard fees, episodes at 20% a year or more)")
    for name, ok, value in checks:
        out.append(f"  {name:40} {'yes' if ok else 'no ':3}  {value}")
    passed = all(ok for _, ok, _ in checks[:3])
    verdict = ("to backtest" if passed and checks[3][1] else "waiting: needs a faster collector" if passed else "dropped at the screen")
    out.append(f"  Verdict: {verdict}")

    out.append("")
    out.append("Pairs by money (standard fees, 20% a year or more): read these pairs' rules before trusting the total")
    for slug, value in sorted(per_pair.items(), key=lambda kv: -kv[1])[:25]:
        p, rs = pairs[slug], [r for r in bar_rows if r["u"] == slug]
        out.append(f"  ${value:8.2f} {len(rs):3} ep  {slug[:44]:44} | {(p.get('us_question') or '')[:60]} | {p.get('us_title') or ''} "
                   f"= {p['pm_title'][:50]} / {p['pm_outcome'][:30]}")

    # Mid prices, for context
    diffs = defaultdict(list)
    for slug, rows in tops.items():
        mids = [abs((r[1] + r[2]) / 2 - (r[3] + r[4]) / 2) for r in rows
                if None not in r[1:5] and r[2] - r[1] <= 0.05 and r[4] - r[3] <= 0.05]
        if mids:
            diffs[phase(pairs[slug], rows[0][0]) if "start" not in pairs[slug] else "games"].append(statistics.median(mids))
    out.append("")
    out.append("Mid prices: each pair's median gap between the two venues' mids, where both spreads are 5c or less")
    for name, vals in diffs.items():
        vals.sort()
        out.append(f"  {name:18} {len(vals):5} pairs: median {statistics.median(vals) * 100:.2f}c, "
                   f"90th percentile {vals[int(0.9 * (len(vals) - 1))] * 100:.2f}c")
    print("\n".join(out))


if __name__ == "__main__":
    main(*sys.argv[1:4])
