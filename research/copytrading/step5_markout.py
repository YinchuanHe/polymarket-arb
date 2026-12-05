"""Step 5: copy markout. A follower buys the same outcome token d minutes after the leader's first fill.

entry price = midpoint at t0+d  (+ an assumed half-spread h; history has midpoints only, so h is a sensitivity, not a measurement)
A signal is copyable at delay d only if a midpoint no older than 180 s exists and it lies in [0.02, 0.98].
fee per dollar staked = rate * (1 - p)   (fee $ = shares * rate * p * (1-p); stake $ = shares * p), rate from the market's feeSchedule.
hold-to-resolution return per $ = payout / p - 1 - fee      (resolved markets only)
24h mark return per $           = mark / p - 1 - fee        (mark = midpoint 24h after t0, or the payout if resolved earlier;
                                                             exit cost NOT subtracted, so this flatters the follower)
Significance: signals are clustered by event (event_slug); SE is the cluster-robust SE of the mean.
Usage: python3 step5_markout.py <group> [<group> ...]
"""
import sys, json, statistics as st, datetime as dt
from collections import defaultdict, Counter
from common import *

NOW = TEST_END + 3600  # signals younger than ~24h at the end of the test window have no 24h mark

def parse(tsz):
    return dt.datetime.fromisoformat(tsz.replace("Z", "+00:00")).timestamp() if tsz else None

def parse_gamma(t):
    # e.g. '2026-11-26 23:25:06.5008+00'
    if not t: return None
    return dt.datetime.strptime(t.split(".")[0].split("+")[0].strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()

def clustered(vals, clusters):
    n = len(vals)
    if n < 2: return (float("nan"),) * 3
    m = sum(vals) / n
    agg = defaultdict(float)
    for v, c in zip(vals, clusters): agg[c] += v - m
    g = len(agg)
    se = (sum(a * a for a in agg.values()) * (g / (g - 1) if g > 1 else 1)) ** 0.5 / n
    return m, se, (m / se if se else float("nan"))

def line(label, vals, clusters):
    if len(vals) < 5:
        print(f"    {label:<44} n={len(vals)} (too few)"); return
    m, se, t = clustered(vals, clusters)
    # equal weight per event: average inside each event first
    ev = defaultdict(list)
    for v, c in zip(vals, clusters): ev[c].append(v)
    evm = [sum(v) / len(v) for v in ev.values()]
    print(f"    {label:<44} n={len(vals):>5} events={len(ev):>4}  mean {m:+7.2%} (cluster SE {se:.2%}, t={t:+.2f})  per-event mean {st.mean(evm):+7.2%}"
          f"  median {st.median(vals):+7.2%}  sd {st.pstdev(vals):6.1%}  win {sum(v > 0 for v in vals)/len(vals):.0%}")

def analyse(group):
    sigs = load(f"signals_{group}.json")
    summ = load(f"wallet_trades_{group}.json")
    print(f"\n################ group: {group} ################")
    active = [s for s in summ if s["fills"] > 0]
    print(f"wallets {len(summ)}, with any test-window fill {len(active)}, truncated at 8k fills {sum(s['truncated'] for s in summ)}; "
          f"fills {sum(s['fills'] for s in summ):,}; signals (wallet x token first buys >= $100) {sum(s['signals'] for s in summ):,}; sampled {len(sigs)}")
    for s in sigs:
        res, mk = s.get("resolution") or {}, s.get("market") or {}
        s["rate"] = mk.get("rate")
        pay = res.get("payouts")
        s["payout"] = (pay[s["outcome_index"]] / sum(pay)) if (res.get("status") == "resolved" and pay and sum(pay) > 0) else None
        s["resolved_ts"] = parse(res.get("resolved_at")) if s["payout"] is not None else None
        if s["payout"] is None and mk.get("closed") is True:
            # some /v2/resolutions rows (UMA lifecycle) carry no payouts; Gamma's closed market gives the final prices
            try:
                s["payout"] = float(json.loads(mk.get("outcomePrices") or "[]")[s["outcome_index"]])
                s["resolved_ts"] = parse_gamma(mk.get("closedTime"))
            except (ValueError, IndexError, TypeError):
                pass
        s["cat"] = (mk.get("feeType") or "none")
    have_fee = [s for s in sigs if s["rate"] is not None]
    print(f"fee schedule found for {len(have_fee)}/{len(sigs)} sampled signals; resolved {sum(s['payout'] is not None for s in sigs)}; "
          f"fee rates: {dict(Counter(s['rate'] for s in sigs))}")
    print(f"first fill was a taker fill: {sum(s['first_is_taker'] for s in sigs)/len(sigs):.0%}")

    def ret(s, key, h, horizon, fee=True):
        p0 = s.get(key)
        if p0 is None or s["rate"] is None: return None
        if key != "lead_px" and not (0.02 <= p0 <= 0.98): return None
        p = min(p0 + h, 0.999)
        f = s["rate"] * (1 - p) if fee else 0.0
        if horizon == "res":
            if s["payout"] is None: return None
            return s["payout"] / p - 1 - f
        if horizon == "now":  # payout if resolved, else the current price reported by Gamma (unbiased w.r.t. which markets resolved early)
            if s["payout"] is not None: return s["payout"] / p - 1 - f
            try: cur = float(json.loads((s.get("market") or {}).get("outcomePrices") or "[]")[s["outcome_index"]])
            except (ValueError, IndexError, TypeError): return None
            return cur / p - 1 - f
        if s["t0"] + 86400 > NOW: return None
        if s["resolved_ts"] is not None and s["resolved_ts"] <= s["t0"] + 86400: mark = s["payout"]
        else: mark = s.get("mark24")
        if mark is None: return None
        return mark / p - 1 - f

    def block(title, subset):
        print(f"\n  -- {title}: {len(subset)} signals, {len({s['event'] for s in subset})} events, {len({s['wallet'] for s in subset})} wallets --")
        for horizon, hl in (("res", "held to resolution (resolved markets only)"), ("now", "held to resolution, unresolved marked at current price"), ("24h", "marked 24h later")):
            print(f"   {hl}")
            v = [(ret(s, "lead_px", 0, horizon, fee=False), s["event"]) for s in subset]; v = [x for x in v if x[0] is not None]
            line("leader at own fill price, no fee", [a for a, _ in v], [b for _, b in v])
            for key, dl in (("m1", "+1 min"), ("m5", "+5 min"), ("m30", "+30 min")):
                for h in (0.0, 0.01):
                    v = [(ret(s, key, h, horizon), s["event"]) for s in subset]; v = [x for x in v if x[0] is not None]
                    line(f"follower {dl}, mid{'+1c' if h else '   '}, after fee", [a for a, _ in v], [b for _, b in v])
            # robustness: edge in cents per share (not per dollar), which is not dominated by cheap long shots
            v = [(ret(s, "m5", 0.01, horizon) * min(s["m5"] + 0.01, 0.999) * 100, s["event"]) for s in subset if ret(s, "m5", 0.01, horizon) is not None]
            if len(v) >= 5:
                m, se, t = clustered([a for a, _ in v], [b for _, b in v])
                print(f"    follower +5 min, mid+1c, after fee, in CENTS PER SHARE: n={len(v)} mean {m:+.2f}c (cluster SE {se:.2f}c, t={t:+.2f})")
            # same-sample comparison so delays are comparable
            both = [s for s in subset if all(ret(s, k, 0, horizon) is not None for k in ("m1", "m5", "m30"))]
            if len(both) >= 5:
                print(f"    same {len(both)} signals copyable at all three delays: " + ", ".join(
                    f"{k} {st.mean([ret(s, k, 0.01, horizon) for s in both]):+.2%}" for k in ("m1", "m5", "m30")) + "  (mid+1c, after fee)")
    block("ALL sampled signals", sigs)
    block("first fill was TAKER (leader crossed the spread)", [s for s in sigs if s["first_is_taker"]])
    block("leader's first-minute stake >= $1,000", [s for s in sigs if s["lead_cash_60s"] >= 1000])
    block("entry mid(+5m) between 0.10 and 0.90", [s for s in sigs if s.get("m5") is not None and 0.10 <= s["m5"] <= 0.90])
    for cat, cnt in Counter(s["cat"] for s in sigs).most_common(4):
        block(f"fee type {cat}", [s for s in sigs if s["cat"] == cat])

    print("\n  -- has the price moved by the time a follower acts? (cents, positive = follower pays more than leader) --")
    for key, dl in (("mid_before", "mid just before leader"), ("m1", "+1 min"), ("m5", "+5 min"), ("m30", "+30 min")):
        d = [(s[key] - s["lead_px"]) * 100 for s in sigs if s.get(key) is not None]
        miss = sum(s.get(key) is None for s in sigs)
        ext = sum(1 for s in sigs if s.get(key) is not None and not (0.02 <= s[key] <= 0.98))
        if d:
            q = st.quantiles(d, n=10)
            print(f"    {dl:<24} n={len(d):>5} mean {st.mean(d):+.2f}c median {st.median(d):+.2f}c  p10 {q[0]:+.1f}c p90 {q[8]:+.1f}c  mean |move| {st.mean(abs(x) for x in d):.2f}c"
                  f"  share above leader px {sum(x > 0 for x in d)/len(d):.0%}  | no fresh mid: {miss}, mid outside 2-98c: {ext}")
    tk = [s for s in sigs if s["first_is_taker"] and s.get("mid_before") is not None]
    if tk:
        print(f"    taker leaders paid {st.mean((s['lead_px'] - s['mid_before']) * 100 for s in tk):+.2f}c over the prior mid on average (n={len(tk)})")
        for key in ("m1", "m5", "m30"):
            d = [(s[key] - s["mid_before"]) * 100 for s in tk if s.get(key) is not None]
            print(f"      mid drift from before the fill to {key}: mean {st.mean(d):+.2f}c, median {st.median(d):+.2f}c (n={len(d)})")

    print("\n  -- practicality --")
    clean = [s for s in summ if not s["truncated"]]
    # truncated wallets are only seen from their oldest fetched fill onwards, so rate = signals / days actually covered
    rates = [s["signals"] / (max(TEST_END - s["first_fill_ts"], 3600) / DAY if s["truncated"] else 30.0) for s in summ if s["fills"]]
    print(f"    copy signals per day, whole group: {sum(rates):.0f} (untruncated wallets only: {sum(s['signals'] for s in clean) / 30:.1f}); per wallet median {st.median(rates):.2f}/day")
    pw = sorted(s["signals"] for s in clean)
    if pw: print(f"    signals per wallet over 30d (untruncated wallets, n={len(clean)}): median {st.median(pw):.0f}, p25 {pw[len(pw)//4]}, p75 {pw[3*len(pw)//4]}, max {pw[-1]}; wallets with zero: {sum(x == 0 for x in pw)}")
    px = sorted(s["m5"] for s in sigs if s.get("m5") is not None)
    if px:
        print(f"    entry mid at +5m: median {st.median(px):.3f}; share <0.10: {sum(p < 0.10 for p in px)/len(px):.0%}, 0.10-0.90: {sum(0.10 <= p <= 0.90 for p in px)/len(px):.0%}, >0.90: {sum(p > 0.90 for p in px)/len(px):.0%}")
    hold = sorted((s["resolved_ts"] - s["t0"]) / 3600 for s in sigs if s["resolved_ts"] is not None and s["resolved_ts"] > s["t0"])
    unres = [s for s in sigs if s["payout"] is None]
    if hold:
        print(f"    time from signal to resolution (resolved, n={len(hold)}): median {st.median(hold):.1f}h, p25 {hold[len(hold)//4]:.1f}h, p75 {hold[3*len(hold)//4]:.1f}h, p90 {hold[9*len(hold)//10]:.1f}h")
    if unres:
        age = sorted((NOW - s["t0"]) / 86400 for s in unres)
        print(f"    still unresolved: {len(unres)}/{len(sigs)} ({len(unres)/len(sigs):.0%}); already open for median {st.median(age):.1f} days")
    lc = sorted(s["lead_cash_60s"] for s in sigs)
    print(f"    leader's first-minute stake: median ${st.median(lc):,.0f}, p25 ${lc[len(lc)//4]:,.0f}, p75 ${lc[3*len(lc)//4]:,.0f}")

for g in sys.argv[1:]:
    analyse(g)
