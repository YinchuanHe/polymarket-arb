"""Report for updown_account.py. Usage: updown_account_report.py OUTDIR

A fill is taken when the taker feed has it too, and rested otherwise. Each fill is scored held to resolution. A taken fill
pays the market's fee, shares x rate x (p(1-p))^exponent; a rested one is credited rebateRate of the fee its taker paid,
an estimate of the maker rebate. t is on per-market sums and on per-UTC-day sums."""
import sys, json, collections, statistics as st
W = sys.argv[1]; load = lambda n: [json.loads(l) for l in open(f"{W}/fills_{n}.jsonl")]
A, T, M, S = load("all"), load("taker"), json.load(open(f"{W}/markets.json")), json.load(open(f"{W}/stats.json")).get("all_time_pnl") or {}
t0, t1 = max(min(t["timestamp"] for t in A), min(t["timestamp"] for t in T)), min(max(t["timestamp"] for t in A), max(t["timestamp"] for t in T))
key = lambda t: (t["transaction_hash"], t["token_id"], t["side"], round(t["price"], 4), round(t["size"], 4))
took = collections.Counter(key(t) for t in T if t0 <= t["timestamp"] <= t1); rows = []
for t in A:
    m = M.get(t["slug"])
    if not (t0 <= t["timestamp"] <= t1) or not m or not m["closed"]: continue
    role = "rested"
    if took[key(t)] > 0: took[key(t)] -= 1; role = "taken"
    p, n, f = t["price"], t["size"], m["feeSchedule"]; fee = n * f["rate"] * (p * (1 - p)) ** f["exponent"]
    won = float(json.loads(m["outcomePrices"])[t["outcome_index"]])
    rows.append(dict(role=role, slug=t["slug"], buy=t["side"] == "BUY", p=p, n=n, usd=n * p, pnl=(1 if t["side"] == "BUY" else -1) * n * (won - p) - (fee if role == "taken" else 0),
                     fee=fee if role == "taken" else 0, rebate=f["rebateRate"] * fee if role == "rested" else 0, sec=t["timestamp"] - int(t["slug"].rsplit("-", 1)[1]), day=t["timestamp"] // 86400, out=t["outcome_index"]))
def t_of(rs, by):
    sums = collections.defaultdict(float)
    for r in rs: sums[r[by]] += r["pnl"]
    xs = list(sums.values()); return st.mean(xs) / (st.stdev(xs) / len(xs) ** 0.5) if len(xs) > 2 else float("nan")
def line(name, rs):
    if not rs: return
    usd, pnl, sh = sum(r["usd"] for r in rs), sum(r["pnl"] for r in rs), sum(r["n"] for r in rs)
    print(f"  {name:28s} {len(rs):6d} fills  ${usd:9,.0f}  fees {sum(r['fee'] for r in rs):6,.0f}  after fees {pnl:+8,.0f} = {100 * pnl / usd:+5.2f}% of dollars, {100 * pnl / sh:+5.2f}c a share"
          f"  t {t_of(rs, 'slug'):+4.1f} by market, {t_of(rs, 'day'):+4.1f} by day  est. maker rebate {sum(r['rebate'] for r in rs):5,.0f}")
if S:
    usd = S["volume_usdc"]; print(f"lifetime: ${usd:,.0f} traded in {S['trade_count']:,} fills; trading before fees {S['trade_pnl']:+,.0f}, fees {S['fees']:+,.0f}, after fees {S['position_pnl']:+,.0f} ({100 * S['position_pnl'] / usd:+.2f}%); "
                               f"taker rebate {S['taker_rebate']:+,.0f}, maker rebate {S['maker_rebate']:+,.0f}, rewards {S['reward_income']:+,.0f}; in all {S['economic_pnl']:+,.0f} ({100 * S['economic_pnl'] / usd:+.2f}%)")
series = collections.Counter(r["slug"].rsplit("-", 1)[0] for r in rows)
print(f"window: {(t1 - t0) / 86400:.1f} days, {len(rows)} fills in {len({r['slug'] for r in rows})} resolved markets, series {dict(series)}; sells {sum(not r['buy'] for r in rows)}; taker-feed fills not matched {sum(took.values())}")
line("every fill", rows)
half = sorted({r["slug"] for r in rows}); half = half[len(half) // 2]
for role in ("rested", "taken"):
    rs = [r for r in rows if r["role"] == role]; print(role); line("all", rs)
    line("first half of the markets", [r for r in rs if r["slug"] < half]); line("second half", [r for r in rs if r["slug"] >= half])
    for lo, hi in ((0, .1), (.1, .4), (.4, .6), (.6, .9), (.9, 1.01)): line(f"price {lo:.2f} to {min(hi, 1):.2f}", [r for r in rs if lo <= r["p"] < hi])
    for lo, hi in ((0, 60), (60, 120), (120, 180), (180, 240), (240, 285), (285, 10 ** 6)): line(f"second {lo} to {min(hi, 300)}", [r for r in rs if lo <= r["sec"] < hi])
per = collections.defaultdict(lambda: dict(cost=0.0, pnl=0.0, sh=[0.0, 0.0], usd=[0.0, 0.0]))
for r in rows:
    x = per[r["slug"]]; x["cost"] += r["usd"]; x["pnl"] += r["pnl"]; x["sh"][r["out"]] += r["n"]; x["usd"][r["out"]] += r["usd"]
cost, pnl = sorted(x["cost"] for x in per.values()), [x["pnl"] for x in per.values()]
pairs = sum(min(x["sh"]) for x in per.values()); paid = sum(min(x["sh"]) * (x["usd"][0] / x["sh"][0] + x["usd"][1] / x["sh"][1]) for x in per.values() if min(x["sh"]) > 0)
print(f"per market: bought a median ${st.median(cost):,.0f}, 90th percentile ${cost[9 * len(cost) // 10]:,.0f}; both sides in {100 * sum(min(x['sh']) > 0 for x in per.values()) / len(per):.0f}%; "
      f"{100 * 2 * pairs / sum(r['n'] for r in rows):.0f}% of shares are an Up and a Down held together, at an average {paid / pairs:.4f} a pair; after fees {st.mean(pnl):+.2f} a market (sd {st.stdev(pnl):.0f}), {sum(p > 0 for p in pnl)} of {len(pnl)} above zero")
size, vol = sorted(r["usd"] for r in rows), [m["volumeNum"] for m in M.values() if m["volumeNum"]]
print(f"fill: median ${st.median(size):.2f}, 90th percentile ${size[9 * len(size) // 10]:.2f}. markets: median ${st.median(vol):,.0f} traded each, ${st.mean(vol) * 288 / 1e6:.1f}M a day over 288 a day; the account is {100 * sum(r['usd'] for r in rows) / sum(vol):.2f}% of it")
