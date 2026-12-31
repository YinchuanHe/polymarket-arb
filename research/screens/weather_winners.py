"""Screen (idea 95): what do the small steady winners of the weather board do?
Usage: weather_winners.py LEADERBOARD.json OUTDIR [FILLS=1500]   (leaderboard.py's file; Data API /v2/trades?user=, read requests only)

The weather board holds more small steady winners than any other (leaderboard_report.py's test: trading profit above
$2,000 before rewards, 2,000 fills or more, average fill under $50, profit at least 2% of dollars traded). For each of them
the last FILLS fills are read twice, once with every fill and once with the fills they took, so each fill is known as
rested or taken. Only daily temperature markets are kept. Printed: totals over the accounts and the median account.
Accounts are counted, never printed; the fills are cached in OUTDIR, which stays out of the repository.
The day of a fill is counted from the date in the market's slug: 0 is the day the temperature is measured (UTC date)."""
import sys, json, os, re, time, collections, statistics, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import requests

BOARD, OUT = sys.argv[1], sys.argv[2]; FILLS = int(sys.argv[3]) if len(sys.argv) > 3 else 1500
D = "https://data-api.polymarket.com/v2"; s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"; os.makedirs(OUT, exist_ok=True)
MONTHS = "january february march april may june july august september october november december".split()


def pull(user, taker):
    rows, cursor = [], None
    while len(rows) < FILLS:
        for a in range(5):
            try:
                r = s.get(D + "/trades", params={"user": user, "limit": 500, "takerOnly": "true" if taker else "false", **({"cursor": cursor} if cursor else {})}, timeout=60)
                if r.status_code == 200: break
            except Exception: pass
            time.sleep(1 + 2 * a)
        else: return None
        j = r.json(); d = j.get("data") or []; rows += d; cursor = (j.get("pagination") or {}).get("next_cursor")
        if not d or not cursor: break
    return [[x["timestamp"], x["side"], x["price"], x["size"], x.get("outcome"), x.get("slug") or "", x.get("transaction_hash"), x.get("token_id")] for x in rows]


def account(user):
    path = f"{OUT}/{user}.json"
    if os.path.exists(path): return json.load(open(path))
    every, took = pull(user, False), pull(user, True)
    out = None if every is None or took is None else {"all": every, "taken": took}
    json.dump(out, open(path, "w")); return out


d = json.load(open(BOARD)); st = d["stats"]; steady = []
for row in d["board"]["weather"]:
    x = st.get(row["user_id"])
    if not x or not x.get("volume_usdc"): continue
    profit = x["trade_pnl"]
    if profit > 2000 and x["trade_count"] >= 2000 and x["volume_usdc"] / x["trade_count"] < 50 and profit >= 0.02 * x["volume_usdc"]: steady.append(row["user_id"])
print(f"small steady winners on the weather board: {len(steady)}", flush=True)
with ThreadPoolExecutor(8) as ex: data = list(ex.map(account, steady))

tot = collections.Counter(); per = []
for a in data:
    if not a: continue
    floor = min(x[0] for x in a["taken"]) if len(a["taken"]) >= FILLS else 0          # the taken list reaches back at least as far as the full list
    taken = collections.Counter((x[6], x[7], x[2], x[3]) for x in a["taken"]); c = collections.Counter()
    for when, side, price, size, outcome, slug, tx, tok in a["all"]:
        m = re.match(r"(highest|lowest)-temperature-in-(.+)-on-([a-z]+)-(\d+)-(\d{4})", slug)
        if not m or when < floor or m.group(3) not in MONTHS: continue
        key = (tx, tok, price, size); took = taken[key] > 0
        if took: taken[key] -= 1
        usd = price * size; day = (dt.date(int(m.group(5)), MONTHS.index(m.group(3)) + 1, int(m.group(4))) - dt.datetime.fromtimestamp(when, dt.timezone.utc).date()).days
        band = "under 0.15" if price < 0.15 else "0.15 to 0.50" if price < 0.50 else "0.50 to 0.85" if price < 0.85 else "0.85 or more"
        for k in ("all", "taken" if took else "rested", "buy" if side == "BUY" else "sell", f"{'buy' if side == 'BUY' else 'sell'} {outcome}",
                  f"{'buy' if side == 'BUY' else 'sell'} {outcome} {band}", "on the day" if day <= 0 else "the day before" if day == 1 else "two days or more before",
                  f"{'taken' if took else 'rested'} {'buy' if side == 'BUY' else 'sell'} {outcome} {band}", "highest" if m.group(1) == "highest" else "lowest"):
            c[k] += usd
        c["fills"] += 1
    if c["all"] > 0: per.append(c); tot.update(c)
print(f"accounts with temperature fills in their last {FILLS}: {len(per)}; fills {tot['fills']:,}; dollars ${tot['all']:,.0f}; median dollars a fill ${statistics.median(c['all'] / c['fills'] for c in per):.1f}")
share = lambda k: (100 * tot[k] / tot["all"], 100 * statistics.median(c[k] / c["all"] for c in per))
for title, keys in (("rested or taken", ("rested", "taken")), ("when", ("two days or more before", "the day before", "on the day")), ("side", ("buy Yes", "buy No", "sell Yes", "sell No")),
                    ("market", ("highest", "lowest"))):
    print(f" {title}: " + "; ".join(f"{k} {share(k)[0]:.0f}% of dollars (median account {share(k)[1]:.0f}%)" for k in keys))
print(" the twelve largest cells of rested-or-taken, side and price (share of dollars; accounts with 10% or more of their own dollars there):")
cells = sorted((k for k in tot if k.split()[0] in ("rested", "taken") and len(k.split()) > 2), key=lambda k: -tot[k])[:12]
for k in cells: print(f"   {k:36} {100 * tot[k] / tot['all']:5.1f}%   {sum(c[k] >= 0.10 * c['all'] for c in per):3} accounts")
