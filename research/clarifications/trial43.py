"""Trial 43: buying the side a clarification note favours, at taker fills 30 to 300 seconds after it posts.
Plan: research/clarifications/PLAN.txt (written before this data was read). Read requests only; no wallets.

  trial43.py OUTDIR feed      every posting dated before 2026-10-15 -> old_feed.json
  trial43.py OUTDIR rows      one row a text and event (its market with the most volume), with the last taker fill
                              before the post -> rows.json; the tape pages are cached unread in OUTDIR/tape/
  trial43.py OUTDIR label     the blind reader: rows priced 5c to 95c -> labels.jsonl (prompt in reader_prompt.txt)
  trial43.py OUTDIR score     fills after the post, the value seven days on or at resolution -> result.txt

The tape is served newest first and takes no time filter, so the price before a post cannot be read without paging
through later fills. `rows` keeps one number from each tape, the last fill before the post, and prints nothing else;
`score` is the first step that reads a fill after a post, and it refuses to run until every row has a label.
The reader is a model run from the command line with every tool switched off (`claude -p --tools ""`): it sees the
note, the question, the rules and the last price before the post, and answers YES, NO or NONE.
"""
import collections
import datetime as dt
import gzip
import json
import math
import os
import re
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

OUT, MODE = sys.argv[1], sys.argv[2]
G, DATA = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com/v2"
CUT, PAGES, CAP, READER = "2026-10-15", 60, 200.0, "sonnet"
s = requests.Session()
s.headers["User-Agent"] = "research-screen/0.1"


def get(url, params):
    for attempt in range(5):
        try:
            r = s.get(url, params=params, timeout=60)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (400, 404, 410):
                return None
        except requests.RequestException:
            pass
        time.sleep(1 + 2 * attempt)
    return None


def ts(x):
    m = re.match(r"(.*\.\d{1,6})\d*Z$", x)
    return dt.datetime.fromisoformat((m.group(1) + "Z" if m else x).replace("Z", "+00:00")).timestamp()


def tape(cond, until):
    """All taker fills of a market back to `until`, newest first, cached. Returns (fills, reached)."""
    path = f"{OUT}/tape/{cond}.json.gz"
    if os.path.exists(path):
        d = json.load(gzip.open(path, "rt"))
        if d["reached"] or d["until"] <= until:
            return d["fills"], d["reached"] or (d["fills"] and d["fills"][-1][0] < until)
    fills, cursor, reached = [], None, False
    for _ in range(PAGES):
        j = get(DATA + "/trades", {"condition": cond, "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})}) or {}
        d = j.get("data") or []
        fills += [[x["timestamp"], x["price"], x["size"], x["side"], x.get("outcome_index")] for x in d]
        cursor = (j.get("pagination") or {}).get("next_cursor")
        if not d or not cursor:
            reached = True
            break
        if d[-1]["timestamp"] < until:
            break
    with gzip.open(path + ".part", "wt") as out:
        json.dump({"until": until, "reached": reached, "fills": fills}, out)
    os.replace(path + ".part", path)
    return fills, reached or bool(fills and fills[-1][0] < until)


def yes(f):
    return f[1] if f[4] == 0 else 1 - f[1]


if MODE == "feed":
    def page(off):
        return get(G + "/market-clarifications", {"limit": 100, "offset": off, "order": "createdAt", "ascending": "true"})
    rows, off, done = [], 0, False
    while not done:
        with ThreadPoolExecutor(8) as ex:
            pages = list(ex.map(page, [off + 100 * i for i in range(16)]))
        for p in pages:
            if not p:
                done = True
                break
            rows += p
            if p[-1]["createdAt"] >= CUT:
                done = True
                break
        off += 1600
    rows = [r for r in rows if r["createdAt"] < CUT and r.get("txTimestamp")]
    json.dump(rows, open(f"{OUT}/old_feed.json", "w"))
    print("postings", len(rows), "texts", len({r["content"] for r in rows}), "text and event", len({(r["content"], r["eventId"]) for r in rows}),
          "from", rows[0]["createdAt"][:10], "to", rows[-1]["createdAt"][:10])

elif MODE == "rows":
    os.makedirs(f"{OUT}/tape", exist_ok=True)
    feed = json.load(open(f"{OUT}/old_feed.json"))
    ids = sorted({r["marketId"] for r in feed})
    mpath = f"{OUT}/markets.json"
    if os.path.exists(mpath):
        mk = {int(k): v for k, v in json.load(open(mpath)).items()}
    else:
        def batch(i):
            out = []
            for closed in ("true", "false"):
                out += get(G + "/markets", [("id", k) for k in ids[i:i + 20]] + [("limit", 100), ("closed", closed)]) or []
            return out
        with ThreadPoolExecutor(8) as ex:
            mk = {int(m["id"]): {k: m.get(k) for k in ("id", "slug", "question", "description", "conditionId", "clobTokenIds", "volume", "closed", "closedTime",
                                                         "outcomePrices", "outcomes", "feesEnabled", "feeSchedule", "endDate", "umaResolutionStatus")}
                  for ms in ex.map(batch, range(0, len(ids), 20)) for m in ms}
        json.dump(mk, open(mpath, "w"))
    groups = collections.defaultdict(list)
    for r in feed:
        if r["marketId"] in mk and mk[r["marketId"]].get("conditionId"):
            groups[r["content"], r["eventId"]].append(r)
    picks = [max(g, key=lambda r: float(mk[r["marketId"]].get("volume") or 0)) for g in groups.values()]

    def one(r):
        m, t0 = mk[r["marketId"]], ts(r["txTimestamp"])
        row = {"id": r["id"], "event": r["eventId"], "market": m["slug"], "t0": t0, "queued": ts(r["queuedAt"]) if r.get("queuedAt") else None,
               "clearBook": bool(r.get("clearBook")), "markets_of_text": len(groups[r["content"], r["eventId"]]), "volume": float(m.get("volume") or 0),
               "text": r["content"], "question": m.get("question"), "rules": m.get("description"), "pre": None, "pre_age": None, "reached": False}
        if row["volume"] <= 0:
            return row
        fills, reached = tape(m["conditionId"], int(t0) - 1)
        before = [f for f in fills if f[0] < int(t0)]
        row["reached"] = bool(reached or before)
        if before:
            last = max(before, key=lambda f: f[0])
            row["pre"], row["pre_age"] = round(yes(last), 4), int(t0) - last[0]
        return row
    need = {}                                   # one pull a market, back to its earliest note
    for r in picks:
        m = mk[r["marketId"]]
        if float(m.get("volume") or 0) > 0:
            need[m["conditionId"]] = min(need.get(m["conditionId"], 9e18), int(ts(r["txTimestamp"])) - 1)
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(lambda kv: tape(*kv) and None, need.items()))
    rows = [one(r) for r in picks]
    rows.sort(key=lambda r: r["t0"])
    json.dump(rows, open(f"{OUT}/rows.json", "w"))
    live = [r for r in rows if r["pre"] is not None and 0.05 <= r["pre"] <= 0.95]
    print("text and event rows", len(rows), "| texts", len({r["text"] for r in rows}), "| no volume", sum(r["volume"] <= 0 for r in rows),
          "| tape did not reach the post", sum(not r["reached"] and r["volume"] > 0 for r in rows), "| no fill before the post", sum(r["reached"] and r["pre"] is None for r in rows),
          "| priced outside 5c to 95c", sum(r["pre"] is not None and not 0.05 <= r["pre"] <= 0.95 for r in rows), "| to label", len(live), "in", len({r["text"] for r in live}), "texts")

elif MODE == "label":
    PROMPT = (
        "You read clarification notes that a prediction market posts on its own markets. For each item you get the note, the market's question, "
        "its rules and the last traded price of YES (0 to 1) before the note was posted. Decide which side the note favours: would a careful "
        "trader who had just read the note expect YES or NO to be worth more than that price?\n"
        "Answer YES if the note makes YES clearly more likely than the price says, NO if it makes NO clearly more likely, and NONE if the note "
        "does not decide the question, only restates the rules, only announces that a clarification may come, or you cannot tell.\n"
        "Use only the text you are given. Do not use anything you may know about how the event turned out.\n"
        "Reply with one line per item and nothing else, in the form `<item number> <YES|NO|NONE>`.")
    open(f"{OUT}/reader_prompt.txt", "w").write(PROMPT + "\n")
    rows = [r for r in json.load(open(f"{OUT}/rows.json")) if r["pre"] is not None and 0.05 <= r["pre"] <= 0.95]
    done = {json.loads(line)["id"] for line in open(f"{OUT}/labels.jsonl")} if os.path.exists(f"{OUT}/labels.jsonl") else set()
    todo = [r for r in rows if r["id"] not in done]
    batches = [todo[i:i + 12] for i in range(0, len(todo), 12)]

    def ask(batch):
        items = "\n\n".join(f"ITEM {i + 1}\nNOTE: {r['text'][:3000]}\nQUESTION: {r['question']}\nRULES: {(r['rules'] or '')[:2500]}\nLAST PRICE OF YES: {r['pre']:.2f}"
                            for i, r in enumerate(batch))
        for _ in range(2):
            p = subprocess.run(["claude", "-p", "--model", READER, "--tools", "", "--strict-mcp-config", "--no-session-persistence", "--system-prompt", PROMPT],
                               input=items, capture_output=True, text=True, timeout=600, cwd=f"{OUT}/empty")
            got = dict(re.findall(r"^\s*(?:ITEM\s*)?(\d+)[\s:.\-]+(YES|NO|NONE)\b", p.stdout, re.M))
            if len(got) == len(batch):
                return [{"id": r["id"], "label": got[str(i + 1)]} for i, r in enumerate(batch)]
        return [{"id": r["id"], "label": got.get(str(i + 1), "UNREAD")} for i, r in enumerate(batch)]
    os.makedirs(f"{OUT}/empty", exist_ok=True)
    with open(f"{OUT}/labels.jsonl", "a") as out, ThreadPoolExecutor(4) as ex:
        for res in ex.map(ask, batches):
            for x in res:
                out.write(json.dumps(x) + "\n")
            out.flush()
    labels = [json.loads(line)["label"] for line in open(f"{OUT}/labels.jsonl")]
    print("rows", len(rows), "labelled", len(labels), dict(collections.Counter(labels)))

elif MODE == "score":
    rows = [r for r in json.load(open(f"{OUT}/rows.json")) if r["pre"] is not None and 0.05 <= r["pre"] <= 0.95]
    labels = {}
    for line in open(f"{OUT}/labels.jsonl"):
        x = json.loads(line)
        labels[x["id"]] = x["label"]
    missing = [r["id"] for r in rows if labels.get(r["id"]) not in ("YES", "NO", "NONE")]
    if missing:
        sys.exit(f"{len(missing)} rows have no final label; no fill after a post is read before they do")
    mk = {v["slug"]: v for v in json.load(open(f"{OUT}/markets.json")).values()}
    WINDOWS = {"30 to 300 s (the rule)": (30, 300), "5 to 30 s": (5, 30), "300 to 900 s": (300, 900)}
    bets = collections.defaultdict(list)          # window -> one dict a market with a bet
    counts = collections.Counter()
    for r in rows:
        lab, m, t0 = labels[r["id"]], mk[r["market"]], int(r["t0"])
        fills, _ = tape(m["conditionId"], t0 - 1)
        fills = sorted(fills)
        week = [f for f in fills if t0 <= f[0] <= t0 + 7 * 86400]
        closed = ts(m["closedTime"].replace(" ", "T").replace("+00", "Z")) if m.get("closed") and m.get("closedTime") else None
        final = float(json.loads(m["outcomePrices"])[0]) if m.get("outcomePrices") else None
        if closed is not None and closed <= t0 + 7 * 86400 and final is not None:
            value, how = final, "resolved"
        elif week:
            value, how = yes(week[-1]), "last fill in seven days"
        else:
            value, how = r["pre"], "no fill after the post"
        r.update(label=lab, value=value, how=how)
        right = "YES" if value > r["pre"] + 0.02 else "NO" if value < r["pre"] - 0.02 else "NONE"
        counts[lab, right] += 1
        if lab == "NONE":
            continue
        fs = m.get("feeSchedule") or {}
        rate = float(fs.get("rate") or 0) if m.get("feesEnabled") else 0.0
        spans = dict(WINDOWS)
        if r["queued"] is not None:
            spans["queue to post, post within 20 s" if t0 - int(r["queued"]) <= 20 else "queue to post, post slower than 20 s"] = (int(r["queued"]) + 1 - t0, 0)
        for name, (lo, hi) in spans.items():
            spent = shares = profit = 0.0
            for f in fills:
                if not t0 + lo <= f[0] < t0 + hi:
                    continue
                if (f[3] == "BUY") != ((f[4] == 0) == (lab == "YES")):       # the taker bought the other side
                    continue
                price = yes(f) if lab == "YES" else 1 - yes(f)                  # what the labelled side cost
                take = min(f[2], (CAP - spent) / price) if price > 0 else 0
                if take <= 0:
                    break
                worth = value if lab == "YES" else 1 - value
                spent += take * price
                shares += take
                profit += take * (worth - price - rate * price * (1 - price))
            if shares:
                bets[name].append({"text": r["text"], "t0": t0, "shares": shares, "spent": spent, "profit": profit, "clear": r["clearBook"], "market": r["market"],
                                   "capped": spent >= CAP - 1e-6})

    def line(name, sel=lambda b: True):
        bs = [b for b in bets[name] if sel(b)]
        by = collections.defaultdict(lambda: [0.0, 0.0, 9e18])
        for b in bs:
            t = by[b["text"]]
            t[0] += b["profit"]
            t[1] += b["shares"]
            t[2] = min(t[2], b["t0"])
        per = sorted((t[2], t[0] / t[1]) for t in by.values())
        if len(per) < 2:
            return f"{name:>38}: {len(bs)} markets, {len(per)} texts"
        x = [p for _, p in per]
        mean, se = statistics.mean(x), statistics.stdev(x) / math.sqrt(len(x))
        h = len(x) // 2
        weeks = (per[-1][0] - per[0][0]) / 604800 or 1
        return (f"{name:>38}: {len(bs):>4} markets, {len(x):>4} texts | {100 * mean:+6.2f}c a share (se {100 * se:.2f}, t {mean / se if se else 0:+.2f}) | halves "
                f"{100 * statistics.mean(x[:h]):+.2f}c, {100 * statistics.mean(x[h:]):+.2f}c | ${sum(b['profit'] for b in bs):+.0f} on ${sum(b['spent'] for b in bs):.0f} "
                f"| {len(bs) / weeks:.1f} bets a week | at the $200 cap {sum(b['capped'] for b in bs)}")
    L = [f"Trial 43, scored {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC. Reader: {READER}, tools off. Rows priced 5c to 95c before the post: {len(rows)} "
         f"in {len({r['text'] for r in rows})} texts, {dt.datetime.fromtimestamp(rows[0]['t0'], dt.timezone.utc):%Y-%m-%d} to "
         f"{dt.datetime.fromtimestamp(rows[-1]['t0'], dt.timezone.utc):%Y-%m-%d}",
         "labels: " + ", ".join(f"{k} {sum(v for (a, _), v in counts.items() if a == k)}" for k in ("YES", "NO", "NONE")),
         "value: " + ", ".join(f"{k} {v}" for k, v in collections.Counter(r["how"] for r in rows).items()),
         "label against where the value ended (more than 2c from the price before): " + ", ".join(
             f"labelled {a} ended {b}: {v}" for (a, b), v in sorted(counts.items())),
         "", "Profit a share is per text (its markets pooled), then the mean over texts; t is over texts."]
    for name in WINDOWS:
        L.append(line(name))
    L += ["", "Reported, not criteria"]
    for name in ("queue to post, post within 20 s", "queue to post, post slower than 20 s"):
        L.append(line(name))
    rule = "30 to 300 s (the rule)"
    L.append(line(rule, lambda b: b["clear"]).replace(rule, "the rule, notes that clear the book"))
    L.append(line(rule, lambda b: not b["clear"]).replace(rule, "the rule, notes that do not"))
    cut = dt.datetime(2026, 7, 1, tzinfo=dt.timezone.utc).timestamp()
    L.append(line(rule, lambda b: b["t0"] < cut).replace(rule, "the rule, posts before 2026-07-01"))
    L.append(line(rule, lambda b: b["t0"] >= cut).replace(rule, "the rule, posts from 2026-07-01"))
    top = sorted(bets[rule], key=lambda b: -abs(b["profit"]))[:8]
    L.append("largest bets of the rule by dollars won or lost:")
    L += [f"  ${b['profit']:+7.0f} on ${b['spent']:.0f}  {b['market'][:70]}" for b in top]
    print("\n".join(L))
    open(f"{OUT}/result.txt", "w").write("\n".join(L) + "\n")
    json.dump([{k: r[k] for k in ("id", "market", "t0", "pre", "label", "value", "how", "clearBook")} for r in rows], open(f"{OUT}/scored_rows.json", "w"))
