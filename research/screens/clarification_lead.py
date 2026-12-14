"""Screen (idea 50): when does the price move around a clarification: before it is written, between writing and
posting, or after the post?
Usage: clarification_lead.py SAMPLE_JSON OUTDIR      (SAMPLE_JSON is sample.json written by clarifications.py prices)

Some notes are written ("createdAt") well before they are posted ("txTimestamp"). For every sampled market priced
2c to 98c before the post whose midpoint ended a day later more than 5c from where it stood an hour before the note
was written, this reads one-minute midpoints (Data API /v2/prices-history) and splits that whole move into three
parts: the hour before the note was written, from writing to posting, and after the post. Notes are grouped by how
long they waited between writing and posting. A move that starts when the note is written, not when it is posted,
means the text reaches some traders before the post. Read requests only.
"""
import json
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

SAMPLE, OUT = sys.argv[1], sys.argv[2]
G, DATA = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com/v2"
s = requests.Session()
s.headers["User-Agent"] = "research-screen/0.1"


def get(url, params):
    for attempt in range(4):
        try:
            r = s.get(url, params=params, timeout=60)
            if r.status_code == 200:
                return r.json()
        except requests.RequestException:
            pass
        time.sleep(1 + attempt)
    return None


def one(row):
    ms = get(G + "/markets", {"slug": row["market"]}) or get(G + "/markets", {"slug": row["market"], "closed": "true"})
    if not ms or not ms[0].get("clobTokenIds"):
        return None
    token, t0, made = json.loads(ms[0]["clobTokenIds"])[0], row["t0"], row["t0"] - row["early"]
    h = (get(DATA + "/prices-history", {"token_id": token, "start": int(made) - 3700, "end": int(t0) + 86400, "limit": 5000, "bucket_seconds": 60}) or {}).get("data") or []
    h = sorted((x["timestamp"], x["price"], x.get("resolution_seconds") or 0) for x in h)
    if not h or h[0][2] > 60:
        return None                      # one-minute buckets are gone for older notes: no timing to read
    last = lambda t: next((p for ts, p, res in reversed(h) if ts + res <= t), None)
    day = [p for ts, p, _ in h if t0 + 3600 < ts <= t0 + 86400]
    a, b, c, d = last(made - 3600), last(made), last(t0), day[-1] if day else None
    if None in (a, b, c, d):
        return None
    return {"id": row["id"], "market": row["market"], "wait": row["early"], "hour_before": a, "written": b, "posted": c, "day": d, "usd10": row["usd10"]}


rows = [r for r in json.load(open(SAMPLE)) if r.get("pre") is not None and 0.02 < r["pre"] < 0.98]
with ThreadPoolExecutor(6) as pool:
    got = [x for x in pool.map(one, rows) if x]
json.dump(got, open(OUT + "/lead.json", "w"))
lines = [f"{len(rows)} sampled markets priced 2c to 98c before the post; one-minute midpoints for {len(got)}"]
for name, lo, hi in (("posted within a minute of writing", 0, 60), ("1 to 10 minutes after", 60, 600), ("10 minutes or more after", 600, 1e9)):
    g = [x for x in got if lo <= x["wait"] < hi]
    big = [x for x in g if abs(x["day"] - x["hour_before"]) > 0.05]
    lines.append(f"\n{name}: {len(g)} markets, {len({x['id'] for x in g})} postings; whole move over 5c in {len(big)}")
    if len(big) < 5:
        continue
    part = lambda x, p, q: (x[q] - x[p]) / (x["day"] - x["hour_before"])
    for label, p, q in (("hour before the note was written", "hour_before", "written"), ("from writing to posting", "written", "posted"), ("after the post", "posted", "day")):
        shares = [part(x, p, q) for x in big]
        cents = [abs(x[q] - x[p]) * 100 for x in big]
        lines.append(f"  {label:<34} median share of the whole move {statistics.median(shares):+5.0%}, mean {statistics.fmean(shares):+5.0%}; "
                     f"median size {statistics.median(cents):4.1f}c; over half the move in {sum(v > 0.5 for v in shares)} of {len(big)}")
    lines.append(f"  median wait {statistics.median(x['wait'] for x in big) / 60:.0f} minutes; dollars traded in the 10 minutes after the post ${sum(x['usd10'] for x in big):,.0f}")
open(OUT + "/lead.txt", "w").write("\n".join(lines) + "\n")
print("\n".join(lines))
