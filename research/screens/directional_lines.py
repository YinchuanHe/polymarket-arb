"""Screen (idea 79): the new "directional" events (lines on one value, listed since 2026-12-14). Do their lines ever cross?
Usage: directional_lines.py OUTDIR     (read requests only: Gamma /events and CLOB POST /books; writes directional_lines.txt)

In a directional event a Yes on a lower line and a No on a higher line can be merged for $1 and a token for each bucket
between them (docs.polymarket.com/concepts/directional-markets). So a pair whose two asks cost under $1 is money back at once
and the bucket tokens for nothing: that is a higher line bid above a lower line's ask. Only the lines have order books.
One read of every open directional event among the 2,100 open events with the most volume today: for each pair of
neighbouring lines, ask(lower Yes) + ask(higher No) - 1 after the taker fee on both, and the shares offered at those asks.
Also what a bucket costs through its two lines (ask of the lower Yes less bid of the higher Yes) against the midpoints."""
import sys, json, time, requests

OUT = sys.argv[1]; G, C = "https://gamma-api.polymarket.com", "https://clob.polymarket.com"
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
events = []
for off in range(0, 2100, 100):
    j = s.get(G + "/events", params={"closed": "false", "limit": 100, "offset": off, "order": "volume24hr", "ascending": "false"}, timeout=40).json()
    if not j: break
    events += [e for e in j if e.get("moduleType") == "directional"]
lines = [f"Read {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}. Open directional events: {len(events)}", ""]
pairs = free = 0
for e in events:
    ms = sorted((m for m in e.get("markets") or [] if m.get("instrumentKind") == "threshold" and not m.get("closed")), key=lambda m: m.get("instrumentIndex") or 0)
    toks = {m["id"]: json.loads(m["clobTokenIds"]) for m in ms}
    books = s.post(C + "/books", json=[{"token_id": t} for m in ms for t in toks[m["id"]]], timeout=40).json()
    book = {b["asset_id"]: b for b in books}
    def best(tok, side):
        lv = (book.get(tok) or {}).get(side) or []
        if not lv: return None, 0.0
        x = (min if side == "asks" else max)(lv, key=lambda l: float(l["price"])); return float(x["price"]), float(x["size"])
    rate = lambda m: float((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0.0
    lines.append(f"{e['slug'][:70]}  listed {(e.get('createdAt') or '')[:10]}  volume today ${float(e.get('volume24hr') or 0):,.0f}  lines {len(ms)}  rewards ${sum(float(r.get('rewardsDailyRate') or 0) for m in ms for r in m.get('clobRewards') or []):,.0f} a day")
    for lo, hi in zip(ms, ms[1:]):
        a, an = best(toks[lo["id"]][0], "asks"); b, bn = best(toks[hi["id"]][1], "asks")      # Yes of the lower line, No of the higher
        bid_hi, _ = best(toks[hi["id"]][0], "bids"); bid_lo, _ = best(toks[lo["id"]][0], "bids"); ask_hi, _ = best(toks[hi["id"]][0], "asks")
        if a is None or b is None: lines.append(f"   {lo.get('groupItemTitle')} / {hi.get('groupItemTitle')}: one side has no ask"); continue
        fee = rate(lo) * a * (1 - a) + rate(hi) * b * (1 - b); cost = a + b + fee - 1; pairs += 1; free += cost < 0
        mid = lambda x, y: (x + y) / 2 if x is not None and y is not None else float("nan")
        lines.append(f"   {str(lo.get('groupItemTitle'))[:18]:18} / {str(hi.get('groupItemTitle'))[:18]:18} Yes ask {a:.3f} + No ask {b:.3f} + fee {fee:.4f} - 1 = {cost:+.4f} "
                     f"for the bucket ({min(an, bn):,.0f} shares); midpoints put it at {mid(bid_lo, a) - mid(bid_hi, ask_hi):+.3f}")
lines += ["", f"Neighbouring pairs read: {pairs}. Pairs that cost under $1 after fees (a bucket for less than nothing): {free}."]
open(OUT + "/directional_lines.txt", "w").write("\n".join(lines) + "\n"); print("\n".join(lines))
