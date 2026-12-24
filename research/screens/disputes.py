"""Screen (idea 74): markets whose proposed resolution was disputed. Is the favourite cheap while the dispute runs?
Usage: disputes.py OUTDIR SETTLED.jsonl [SETTLED.jsonl ...]   (SETTLED files are settled_census.py's; public Data API only)

A settled market's Gamma row lists its UMA states in order, e.g. proposed, disputed, proposed, resolved. Most rows carry each
state twice (proposed, proposed, disputed, disputed, ...), so a run of the same state is counted once. Gamma gives no time
for a dispute, so the window is cut from the close backwards: the taker fills from 36 hours to 1 hour before the market closed
(tape cached in OUTDIR/tape, [time, price, shares, side, outcome index]; wallets are not read). A market disputed twice goes
to a vote of two days or more, so its whole window lies inside the dispute; for a market disputed once that is not certain,
and the two are printed apart.
The bet: every taker BUY in the window of a side priced 0.50 to 0.97, at its fill price plus the fee, held to settlement.
Prints, apart for games (sports and esports, whose window can hold fills made in play) and for the rest, by number of
disputes and price band: markets, events, dollars bought, the gain on them, and the gain a share with
a standard error clustered by event. Also how often the side that was the favourite in the window won."""
import sys, json, gzip, os, time, math, collections, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import requests

OUT, FILES = sys.argv[1], sys.argv[2:]
D = "https://data-api.polymarket.com/v2"; s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
os.makedirs(OUT + "/tape", exist_ok=True); FROM, TO = 36 * 3600, 3600; PAGES = 40


def ts(x):
    x = x.strip().replace(" ", "T").replace("Z", "+00:00")
    if x.endswith("+00"): x += ":00"
    if "+" not in x[10:]: x += "+00:00"
    head, zone = x[:-6], x[-6:]
    return dt.datetime.fromisoformat(head.split(".")[0] + zone).timestamp()


def get(url, params):
    for a in range(5):
        try:
            r = requests.get(url, params=params, timeout=40, headers=s.headers)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + a)
    return None


def tape(r):
    path = f"{OUT}/tape/{r['cond']}.json.gz"
    if os.path.exists(path): return json.load(gzip.open(path, "rt"))
    fills, cursor = [], None
    for _ in range(PAGES):
        j = get(D + "/trades", {"condition": r["cond"], "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})}) or {}
        d = j.get("data") or []
        fills += [[x["timestamp"], x["price"], x["size"], x["side"], x.get("outcome_index")] for x in d]
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not d or not cursor or d[-1]["timestamp"] < r["t1"] - FROM: break
    with gzip.open(path + ".part", "wt") as out: json.dump(fills, out)
    os.replace(path + ".part", path)
    return fills


rows = {}
for f in FILES:
    for l in open(f):
        r = json.loads(l); runs = [x for i, x in enumerate(r["uma"]) if i == 0 or x != r["uma"][i - 1]]; n = runs.count("disputed")
        if not n: continue
        try: r["t1"] = ts(r["closed"])
        except Exception: continue
        r["n"] = n; rows[r["cond"]] = r
rows = list(rows.values())
print(f"disputed and settled: {len(rows)} markets in {len({r['event'] for r in rows})} events; "
      f"once {sum(r['n'] == 1 for r in rows)}, twice or more {sum(r['n'] > 1 for r in rows)}", flush=True)
with ThreadPoolExecutor(8) as ex: tapes = list(ex.map(tape, rows))

def game(r): return any(t in ("Sports", "Esports", "Games") for t in r["tags"])


bets = []   # (disputes, event, market, price paid, shares, won, fee a share, a game)
fav = collections.Counter()
for r, fills in zip(rows, tapes):
    rate = r["fee"] or 0; inside = [x for x in fills if r["t1"] - FROM <= x[0] <= r["t1"] - TO]
    if inside:
        last = inside[0]; yes_price = last[1] if last[4] == 0 else 1 - last[1]   # newest first
        side = 0 if yes_price >= 0.5 else 1
        fav[(min(r["n"], 2), "won" if (r["yes"] == 1.0) == (side == 0) else "lost")] += 1
    for t, price, size, side, idx in inside:
        if side != "BUY" or idx not in (0, 1) or not 0.50 <= price <= 0.97: continue
        won = (r["yes"] == 1.0) == (idx == 0)
        bets.append((min(r["n"], 2), r["event"], r["cond"], price, size, won, rate * price * (1 - price), game(r)))


def line(sel):
    by = collections.defaultdict(lambda: [0.0, 0.0])
    for n, ev, c, p, sh, won, fee, _ in sel:
        by[ev][0] += sh * ((1.0 if won else 0.0) - p - fee); by[ev][1] += sh
    k = len(by); shares = sum(v[1] for v in by.values()); gain = sum(v[0] for v in by.values())
    if k < 2 or not shares: return None
    m = gain / shares
    se = math.sqrt(k / (k - 1) * sum((v[0] - m * v[1]) ** 2 for v in by.values())) / shares
    return len({b[2] for b in sel}), k, sum(b[3] * b[4] for b in sel), gain, 100 * m, 100 * se, m / se if se else 0


lines = [f"Disputed markets settled in the collection: {len(rows)} in {len({r['event'] for r in rows})} events. Taker buys of a side "
         "priced 0.50 to 0.97, from 36 hours to 1 hour before the close, held to settlement, fee in.",
         f"The favourite of the last fill in the window won: disputed once {fav[(1, 'won')]} of {fav[(1, 'won')] + fav[(1, 'lost')]}, "
         f"twice or more {fav[(2, 'won')]} of {fav[(2, 'won')] + fav[(2, 'lost')]}.", "",
         f"{'disputes':10} {'price':11} {'mkts':>5} {'evts':>5} {'bought $':>10} {'gain $':>9} {'c/share':>8} {'se':>6} {'t':>6}"]
for kind, is_game in (("not a game", False), ("a game", True)):
    lines.append(f"{kind}: {sum(1 for r in rows if game(r) == is_game)} markets (a game's window can hold fills made while it was played)")
    for n, name in ((1, "once"), (2, "twice+"), (0, "all")):
        for lo, hi in ((.50, .97), (.50, .80), (.80, .90), (.90, .97)):
            x = line([b for b in bets if b[7] == is_game and (n == 0 or b[0] == n) and lo <= b[3] <= hi])
            if x: lines.append(f"{name:10} {lo:.2f}-{hi:.2f}  {x[0]:5d} {x[1]:5d} {x[2]:10,.0f} {x[3]:+9,.0f} {x[4]:+8.2f} {x[5]:6.2f} {x[6]:+6.2f}")
# without the largest event, and the events by dollars
by = collections.defaultdict(lambda: [0.0, 0.0])
bets = [b for b in bets if not b[7]]   # from here on, markets that are not games
for b in bets: by[b[1]][0] += b[3] * b[4]; by[b[1]][1] += b[4] * ((1.0 if b[5] else 0.0) - b[3] - b[6])
lines += ["", "Not games: events by dollars bought (bought, gain):"] + [f"  {ev[:60]:60} {v[0]:10,.0f} {v[1]:+9,.0f}" for ev, v in sorted(by.items(), key=lambda kv: -kv[1][0])[:12]]
if by:
    top = max(by, key=lambda ev: by[ev][0]); x = line([b for b in bets if b[1] != top])
    if x: lines.append(f"Without the largest event: bought ${x[2]:,.0f}, gain ${x[3]:+,.0f}, {x[4]:+.2f}c a share (se {x[5]:.2f}, t {x[6]:+.2f})")
# games again, only fills made after play: at least six hours after the scheduled start (a game's end date) and an hour before the close
late = collections.defaultdict(lambda: [0.0, 0.0, None])
for r, fills in zip(rows, tapes):
    if not game(r): continue
    try: te = ts(r["end"])
    except Exception: continue
    for t, price, size, side, idx in fills:
        if side == "BUY" and idx in (0, 1) and 0.50 <= price <= 0.97 and te + 6 * 3600 <= t <= r["t1"] - TO:
            won = (r["yes"] == 1.0) == (idx == 0); a = late[r["cond"]]
            a[0] += size * ((1.0 if won else 0.0) - price - (r["fee"] or 0) * price * (1 - price)); a[1] += size; a[2] = r["event"]
if late:
    per = [a[0] / a[1] for a in late.values()]
    lines += ["", f"Games, fills at least six hours after the scheduled start: {len(late)} markets in {len({a[2] for a in late.values()})} events had a taker buy of a "
              f"side at 0.50 to 0.97; {sum(x > 0 for x in per)} were up; mean over markets {100 * sum(per) / len(per):+.2f}c a share."]
open(OUT + "/disputes.txt", "w").write("\n".join(lines) + "\n")
print("\n".join(lines))
