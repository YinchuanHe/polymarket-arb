"""Screen (idea 49): is the same question listed twice on Polymarket, and do the two books disagree?
Reads public Gamma (/markets/keyset, open markets) and the public CLOB (POST /books). Read requests only.

  twin_markets.py OUTDIR list            every open market, slimmed -> markets.jsonl (a few minutes)
  twin_markets.py OUTDIR pairs           candidate twins -> candidates.json / candidates.txt
  twin_markets.py OUTDIR books [N] [S]   N reads S seconds apart of the pairs in OUTDIR/twins.json -> books.jsonl / books.txt

A candidate pair has two conditionIds, the same end day, and questions that are equal after normalising ("exact": two
events; "same_event": one event) or equal but for one added word ("added_word": "not", "US", ...). A question text used
by more than five events is a template ("Exact Score: Any Other Score?") and is only counted. Questions that differ by
one swapped word (a team, a strike, a time) are different questions and are not listed.
"pairs" writes twins.json (if absent) with the exact pairs whose rule texts are also equal. Read both rule texts of every
candidate and edit twins.json by hand: a pair is [conditionId A, conditionId B, "same" or "inverse", note]; "inverse" when
B asks the opposite question, and the note says whether the rules are equal ("twin") or how they differ.
Cost of a locked pair = ask(YES, A) + ask(NO, B) + taker fees (rate x p x (1-p) a share); under $1 is a profit at settlement."""
import sys, os, json, re, time, itertools, collections, requests
OUT, MODE = sys.argv[1], sys.argv[2]
G, CLOB = "https://gamma-api.polymarket.com", "https://clob.polymarket.com"
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
KEEP = ("id", "question", "conditionId", "slug", "endDate", "createdAt", "version", "clobTokenIds", "outcomes", "description",
        "resolutionSource", "negRisk", "feesEnabled", "feeSchedule", "volume24hr", "bestBid", "bestAsk", "acceptingOrders",
        "questionID", "resolvedBy", "feeType", "resolutionMechanism")

def get(url, **params):
    for a in range(5):
        try:
            r = s.get(url, params=params, timeout=90)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(1 + 2 * a)
    raise SystemExit(f"no answer from {url}")

def norm(x): return re.sub(r"[^a-z0-9.\-]+", " ", (x or "").lower()).strip()
def load(): return [json.loads(l) for l in open(f"{OUT}/markets.jsonl")]
def rate(m): return ((m.get("feeSchedule") or {}).get("rate") or 0) if m.get("feesEnabled") else 0

if MODE == "list":
    cursor, n = None, 0
    with open(f"{OUT}/markets.jsonl", "w") as f:
        while True:
            page = get(G + "/markets/keyset", closed="false", limit=100, **({"after_cursor": cursor} if cursor else {}))
            for m in page.get("markets") or []:
                d = {k: m.get(k) for k in KEEP}; e = (m.get("events") or [{}])[0]
                d["event"], d["eventSlug"] = e.get("id"), e.get("slug"); f.write(json.dumps(d) + "\n"); n += 1
            cursor = page.get("next_cursor")
            if not page.get("markets") or not cursor: break
            if n % 5000 == 0: print(n, flush=True)
    print("open markets", n)

elif MODE == "pairs":
    ms = [m for m in load() if m.get("conditionId") and m.get("question")]
    print("open markets", len(ms), "by version", dict(collections.Counter(m.get("version") for m in ms)),
          "created since 2026-12-01", sum((m.get("createdAt") or "") >= "2026-12-01" for m in ms))
    events, exact, near = collections.defaultdict(set), collections.defaultdict(list), collections.defaultdict(list)
    for m in ms: events[norm(m["question"])].add(m.get("event"))
    for m in ms:
        day, q = (m.get("endDate") or "")[:10], norm(m["question"]); words = q.split()
        exact[(day, q)].append(m)
        if len(events[q]) > 5: continue          # a template shared by many events ("Exact Score: Any Other Score?")
        near[(day, q)].append(m)                 # one word added: the longer question minus that word equals the shorter one
        for i in range(len(words)): near[(day, " ".join(words[:i] + words[i + 1:]))].append(m)
    seen, rows, count = set(), [], collections.Counter()
    def add(kind, a, b):
        key = tuple(sorted((a["conditionId"], b["conditionId"])))
        if a["conditionId"] == b["conditionId"] or key in seen: return
        seen.add(key); qa, qb = norm(a["question"]), norm(b["question"])
        if kind == "exact" and a.get("event") != b.get("event") and len(events[qa]) > 5: kind = "template"
        elif kind == "exact" and a.get("event") == b.get("event"): kind = "same_event"
        elif kind == "added_word" and (a.get("event") == b.get("event") or len(qa.split()) == len(qb.split())): return
        count[(kind, "/".join(sorted((str(a.get("version")), str(b.get("version"))))))] += 1
        if kind != "template":
            rows.append({"kind": kind, "same_rules": norm(a.get("description")) == norm(b.get("description")), "a": a, "b": b})
    for g in exact.values():
        for a, b in itertools.combinations(g, 2): add("exact", a, b)
    for g in near.values():
        for a, b in itertools.combinations(g, 2): add("added_word", a, b)
    json.dump(rows, open(f"{OUT}/candidates.json", "w"))
    if not os.path.exists(f"{OUT}/twins.json"):
        json.dump([[r["a"]["conditionId"], r["b"]["conditionId"]] for r in rows if r["kind"] == "exact" and r["same_rules"]], open(f"{OUT}/twins.json", "w"))
    with open(f"{OUT}/candidates.txt", "w") as f:
        for r in rows:
            a, b = r["a"], r["b"]
            f.write(f"{r['kind']} same_rules={r['same_rules']} versions={a.get('version')}/{b.get('version')} end={a.get('endDate')}/{b.get('endDate')}\n"
                    f"  A {a['question']} [{a['slug']}] event={a.get('eventSlug')} vol24h={a.get('volume24hr')} bid/ask={a.get('bestBid')}/{a.get('bestAsk')}\n"
                    f"  B {b['question']} [{b['slug']}] event={b.get('eventSlug')} vol24h={b.get('volume24hr')} bid/ask={b.get('bestBid')}/{b.get('bestAsk')}\n")
    for k, v in sorted(count.items()): print("kind, versions:", k, v)

elif MODE == "books":
    N, S = int(sys.argv[3]) if len(sys.argv) > 3 else 1, float(sys.argv[4]) if len(sys.argv) > 4 else 300
    by = {m["conditionId"]: m for m in load()}
    pairs = [(by[p[0]], by[p[1]], p[2] if len(p) > 2 else "same", p[3] if len(p) > 3 else "twin") for p in json.load(open(f"{OUT}/twins.json"))]
    toks = sorted({t for a, b, _, _ in pairs for m in (a, b) for t in json.loads(m["clobTokenIds"])})
    def ask(book):                               # best ask and the shares resting at it
        asks = sorted((float(x["price"]), float(x["size"])) for x in (book or {}).get("asks") or [])
        return asks[0] if asks else (None, 0)
    def leg(m, p): return p + rate(m) * p * (1 - p)
    with open(f"{OUT}/books.jsonl", "a") as f, open(f"{OUT}/books.txt", "a") as txt:
        for n in range(N):
            books, t0 = {}, time.time()
            r = s.post(CLOB + "/books", json=[{"token_id": t} for t in toks], timeout=60)   # one request: every book at the same moment
            for b in r.json() if r.status_code == 200 else []: books[b["asset_id"]] = b
            for a, b, kind, note in pairs:
                (ya, na), (yb, nb) = json.loads(a["clobTokenIds"]), json.loads(b["clobTokenIds"])
                if kind == "inverse": yb, nb = nb, yb                                        # B asks the opposite: its NO is A's YES
                for name, x, tx, y, ty in (("YES A + NO B", a, ya, b, nb), ("YES B + NO A", b, yb, a, na)):
                    (px, sx), (py, sy) = ask(books.get(tx)), ask(books.get(ty))
                    cost = leg(x, px) + leg(y, py) if px and py else None
                    row = {"t": t0, "a": a["slug"], "b": b["slug"], "kind": kind, "note": note, "side": name, "ask_x": px, "ask_y": py,
                           "shares": min(sx, sy), "raw": px + py if cost else None, "cost_with_fees": cost, "fee_rates": [rate(x), rate(y)]}
                    f.write(json.dumps(row) + "\n")
                    line = (f"{time.strftime('%H:%M:%S', time.gmtime(t0))} [{note}, {kind}] {a['slug'][:42]} | {b['slug'][:42]} {name} (in A's terms): "
                            f"asks {px} + {py} = {row['raw'] and round(row['raw'], 4)}, with fees {cost and round(cost, 4)}, shares {row['shares']}")
                    print(line, flush=True); txt.write(line + "\n")
            if n < N - 1: time.sleep(S)
