"""Screen: does an account make its money from buying both sides of a market for under $1, or from the side it holds more of?
Usage: account_pairs.py OUTDIR   (OUTDIR as updown_account.py left it; works for any slug, unlike updown_account_report.py)

For each market the shares bought of the two outcomes are split into pairs (the smaller holding of each) and the
rest (the excess of one side). A pair pays $1 whatever happens, so its profit is 1 minus what the two sides cost on
average; the rest wins or loses with the outcome. A fill is taken when the taker feed has it too, rested otherwise.
Fees: what each market charged then (takers only), and what today's rate of 0.05 x p x (1 - p) would charge."""
import collections
import json
import statistics
import sys
import time

W = sys.argv[1]
TODAY = 0.05
load = lambda n: [json.loads(line) for line in open(f"{W}/fills_{n}.jsonl")]  # noqa: E731
A, T, M = load("all"), load("taker"), json.load(open(f"{W}/markets.json"))
for m in M.values():
    m["outcomePrices"] = json.loads(m["outcomePrices"] or "[]")
S = json.load(open(f"{W}/stats.json")).get("all_time_pnl") or {}
t0 = max(min(t["timestamp"] for t in A), min(t["timestamp"] for t in T))
t1 = min(max(t["timestamp"] for t in A), max(t["timestamp"] for t in T))
key = lambda t: (t["transaction_hash"], t["token_id"], t["side"], round(t["price"], 4), round(t["size"], 4))  # noqa: E731
took = collections.Counter(key(t) for t in T if t0 <= t["timestamp"] <= t1)
day = lambda ts: time.strftime("%Y-%m-%d", time.gmtime(ts))  # noqa: E731

print(f"lifetime (account totals): profit ${S.get('realized_pnl', 0):,.0f} on ${S.get('volume', 0):,.0f} traded in {S.get('trade_count', 0):,} trades; "
      f"fees charged ${-S.get('fees', 0):,.0f}, refunded ${S.get('fees_refunded', 0):,.0f}, maker rebate ${S.get('maker_rebate', 0):,.0f}, unrealised ${S.get('unrealized_pnl', 0):,.2f}")
print(f"newest fill {day(max(t['timestamp'] for t in A))}; the sample is the last {len(A):,} fills, {day(t0)} to {day(t1)}; sells among them: {sum(t['side'] != 'BUY' for t in A)}")

books = collections.defaultdict(lambda: {"sh": [0.0, 0.0], "cost": [0.0, 0.0], "fee": 0.0, "fee_today": 0.0, "taken": 0.0, "usd": 0.0, "day": 0})
for t in A:
    m = M.get(t["slug"])
    if not (t0 <= t["timestamp"] <= t1) or t["side"] != "BUY" or not m or not m["closed"] or sorted(m["outcomePrices"]) != ["0", "1"]:
        continue
    b, i, p, n = books[t["slug"]], t["outcome_index"], t["price"], t["size"]
    b["sh"][i] += n
    b["cost"][i] += p * n
    b["usd"] += p * n
    b["day"] = t["timestamp"] // 86400
    if took[key(t)] > 0:
        took[key(t)] -= 1
        f = m.get("feeSchedule") or {}
        b["fee"] += n * (f.get("rate") or 0) * (p * (1 - p)) ** (f.get("exponent") or 1)
        b["fee_today"] += n * TODAY * p * (1 - p)
        b["taken"] += p * n

rows = []
for slug, b in books.items():
    win = M[slug]["outcomePrices"].index("1")
    pairs = min(b["sh"])
    avg = [b["cost"][i] / b["sh"][i] if b["sh"][i] else 0.0 for i in (0, 1)]
    big = 0 if b["sh"][0] >= b["sh"][1] else 1
    rest = b["sh"][big] - pairs
    rows.append({"day": b["day"], "usd": b["usd"], "taken": b["taken"], "fee": b["fee"], "fee_today": b["fee_today"], "pairs": pairs,
                 "pair_cost": avg[0] + avg[1] if pairs else None, "pair_gain": pairs * (1 - avg[0] - avg[1]) if pairs else 0.0,
                 "rest": rest, "rest_price": avg[big], "rest_gain": rest * ((big == win) - avg[big]), "rest_won": big == win,
                 "gain": b["sh"][win] - b["usd"]})


def t_by_day(values):
    sums = collections.defaultdict(float)
    for r, v in values:
        sums[r["day"]] += v
    x = list(sums.values())
    return statistics.mean(x) / (statistics.stdev(x) / len(x) ** .5) if len(x) > 2 and statistics.stdev(x) else float("nan")


usd = sum(r["usd"] for r in rows)
gain, pair_gain, rest_gain = (sum(r[k] for r in rows) for k in ("gain", "pair_gain", "rest_gain"))
fee, fee_today, taken = (sum(r[k] for r in rows) for k in ("fee", "fee_today", "taken"))
both = [r for r in rows if r["pairs"] > 0]
pair_shares = sum(r["pairs"] for r in rows)
print(f"\n{len(rows):,} resolved markets on {len({r['day'] for r in rows})} days, ${usd:,.0f} bought; taken ${taken:,.0f} ({taken / usd:.0%}), rested ${usd - taken:,.0f}")
print(f"both sides held in {len(both):,} markets ({len(both) / len(rows):.0%}); {2 * pair_shares / sum(r['pairs'] * 2 + r['rest'] for r in rows):.0%} of all shares are in pairs")
print(f"a pair cost on average {sum(r['pair_cost'] * r['pairs'] for r in both) / pair_shares:.4f} (median market {statistics.median(r['pair_cost'] for r in both):.4f}); "
      f"under 1.00 in {sum(r['pair_cost'] < 1 for r in both) / len(both):.0%} of those markets")
print(f"\nprofit before fees ${gain:,.0f} ({gain / usd:+.2%} of dollars bought), t by day {t_by_day((r, r['gain']) for r in rows):.1f}")
print(f"  from pairs (1 minus pair cost)      ${pair_gain:>12,.0f}   t by day {t_by_day((r, r['pair_gain']) for r in rows):.1f}")
print(f"  from the side held in excess        ${rest_gain:>12,.0f}   t by day {t_by_day((r, r['rest_gain']) for r in rows):.1f}")
ex = [r for r in rows if r["rest"] > 1]
print(f"    the excess side: {len(ex):,} markets, average price {sum(r['rest_price'] * r['rest'] for r in ex) / sum(r['rest'] for r in ex):.3f}, "
      f"won {sum(r['rest'] for r in ex if r['rest_won']) / sum(r['rest'] for r in ex):.1%} of its shares")
print(f"fees its taken fills were charged then ${fee:,.0f}; the same fills at today's rate ${fee_today:,.0f}")
print(f"profit after the fees of then ${gain - fee:,.0f}; after today's fees ${gain - fee_today:,.0f} ({(gain - fee_today) / usd:+.2%})")
print("\nby dollars bought in a market:")
for lo, hi in ((0, 100), (100, 1000), (1000, 10000), (10000, 1e9)):
    g = [r for r in rows if lo <= r["usd"] < hi]
    if g:
        print(f"  ${lo:>6,} to ${hi:>13,.0f}: {len(g):>5} markets, ${sum(r['usd'] for r in g):>11,.0f} bought, profit ${sum(r['gain'] for r in g):>10,.0f}, "
              f"of it pairs ${sum(r['pair_gain'] for r in g):>10,.0f}, excess ${sum(r['rest_gain'] for r in g):>10,.0f}")

# When in the window it buys, for the markets whose slug ends in the start time (5- and 15-minute markets).
cells = collections.defaultdict(lambda: [0, 0.0, 0.0, 0.0, 0.0])  # fills, shares, dollars, shares that won, profit
took = collections.Counter(key(t) for t in T if t0 <= t["timestamp"] <= t1)
for t in A:
    m, parts = M.get(t["slug"]), t["slug"].rsplit("-", 2)
    if not (t0 <= t["timestamp"] <= t1) or not m or sorted(m["outcomePrices"]) != ["0", "1"] or not parts[-1].isdigit() or parts[-2] not in ("5m", "15m"):
        continue
    left = int(parts[-1]) + (300 if parts[-2] == "5m" else 900) - t["timestamp"]
    when = "after the end" if left <= 0 else "last 10 s" if left <= 10 else "10 to 30 s left" if left <= 30 else "30 to 60 s left" if left <= 60 else "1 to 2 min left" if left <= 120 else "earlier"
    role = "taken" if took[key(t)] > 0 else "rested"
    took[key(t)] -= role == "taken"
    won = m["outcomePrices"][t["outcome_index"]] == "1"
    for k in ((role, when), (role, "all"), ("price " + ("under 0.50" if t["price"] < 0.5 else "0.50 to 0.80" if t["price"] < 0.8 else "0.80 to 0.95" if t["price"] < 0.95 else "0.95 and over"), "all")):
        c = cells[k]
        c[0] += 1; c[1] += t["size"]; c[2] += t["price"] * t["size"]; c[3] += t["size"] * won; c[4] += t["size"] * (won - t["price"])
print("\n5- and 15-minute markets, by how the fill was made and when (profit before fees, held to resolution):")
order = ["all", "earlier", "1 to 2 min left", "30 to 60 s left", "10 to 30 s left", "last 10 s", "after the end"]
for k in sorted(cells, key=lambda k: (k[0], order.index(k[1]))):
    n, sh, usd_, won_, g = cells[k]
    print(f"  {k[0]:<20} {k[1]:<16} {n:>6} fills ${usd_:>11,.0f}  average price {usd_ / sh:.3f}  won {won_ / sh:.1%}  profit ${g:>9,.0f} ({g / sh * 100:+.2f}c a share)")
