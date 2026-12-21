"""Screen (idea 58): can a reader of the airport reports price the daily "highest temperature in <city>" bins?
Reads public Gamma /events (tag highest-temperature), the Aviation Weather Center METAR list each event names as its
resolution source (aviationweather.gov/api/data/metar), the public Data API /v2/trades (taker fills) and CLOB /books.
Read requests only; wallets are counted through a short hash, never written.

  temp_running_max.py OUTDIR pull FROM TO    settled events with eventDate FROM..TO (YYYY-MM-DD) -> events.json, metar/, tape/
  temp_running_max.py OUTDIR report          the numbers -> report.txt
  temp_running_max.py OUTDIR live            today's open events: running maximum now against the books -> live.txt

The rules (read from each event): the highest temperature in any routine report (a line not starting SPECI) whose time
stamp falls on the local date; the T group in tenths of a degree C where a report has one, else the whole-degree body
group; Fahrenheit cities convert and round half up. A bin is "dead" from the first report that puts the running maximum
above its top. Report times are the observation time stamps; the publication time is some minutes later and is not known.
YES-equivalent price of a fill = price for a Yes token, 1 - price for a No token. Fee a share = rate * p * (1 - p)."""
import sys, os, re, json, math, time, hashlib, collections, statistics, datetime as dt, requests
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo
OUT, MODE = sys.argv[1], sys.argv[2]
G, DATA, CLOB = "https://gamma-api.polymarket.com", "https://data-api.polymarket.com/v2", "https://clob.polymarket.com"
s = requests.Session(); s.headers["User-Agent"] = "research-screen/0.1"
TZ = dict(RKSI="Asia/Seoul", RJTT="Asia/Tokyo", LFPB="Europe/Paris", ZSPD="Asia/Shanghai", RKPK="Asia/Seoul", EDDM="Europe/Berlin", NZWN="Pacific/Auckland",
          ZBAA="Asia/Shanghai", LEMD="Europe/Madrid", KMIA="America/New_York", SAEZ="America/Argentina/Buenos_Aires", EGLC="Europe/London", KLGA="America/New_York",
          ZUUU="Asia/Shanghai", LIMC="Europe/Rome", KDAL="America/Chicago", KATL="America/New_York", EFHK="Europe/Helsinki", ZGSZ="Asia/Shanghai", KORD="America/Chicago",
          KLAX="America/Los_Angeles", KHOU="America/Chicago", ZGGG="Asia/Shanghai", RCSS="Asia/Taipei", EHAM="Europe/Amsterdam", VILK="Asia/Kolkata", ZHHH="Asia/Shanghai",
          WSSS="Asia/Singapore", ZUCK="Asia/Shanghai", CYYZ="America/Toronto", LLBG="Asia/Jerusalem", KAUS="America/Chicago", EPWA="Europe/Warsaw", LTAC="Europe/Istanbul",
          UUWW="Europe/Moscow", OPKC="Asia/Karachi", SBGR="America/Sao_Paulo", WMKK="Asia/Kuala_Lumpur", KSFO="America/Los_Angeles", MMMX="America/Mexico_City",
          ZSQD="Asia/Shanghai", RPLL="Asia/Manila", OEJN="Asia/Riyadh", LTFM="Europe/Istanbul", KSEA="America/Los_Angeles", KDEN="America/Denver",
          FACT="Africa/Johannesburg", MPMG="America/Panama")

def get(url, params=None, text=False):
    for a in range(5):
        try:
            r = s.get(url, params=params, timeout=60)
            if r.status_code == 200: return r.text if text else r.json()
            if r.status_code in (400, 404, 410): return None
        except Exception: pass
        time.sleep(1 + 2 * a)
    return None
def half_up(x): return math.floor(x + 0.5)

def edges(title):                                                      # "61°F or below", "62-63°F", "48°F to 49°F", "-6°C", "16°C or higher" -> (lowest, highest) whole degree
    m = re.match(r"(-?\d+)(?:°[CF] to |-)(-?\d+)°", title) or re.match(r"(-?\d+)()°", title); a = int(m.group(1)); b = int(m.group(2) or a)
    return (-999, a) if "below" in title else (a, 999) if "higher" in title else (a, b)

def events(closed, lo, hi):
    """Events of the tag with eventDate in lo..hi, reduced to what the screen uses."""
    rows, off = [], 0
    while True:
        page = get(G + "/events", {"tag_slug": "highest-temperature", "closed": closed, "limit": 100, "offset": off, "end_date_min": lo + "T00:00:00Z"}) or []
        rows += page; off += 100
        if len(page) < 100: break
    out = []
    for e in rows:
        d = e.get("description") or ""; st = re.search(r"\(([A-Z]{4})\)", d)
        if "hourly temperature remark" not in d or not st or st.group(1) not in TZ or not lo <= (e.get("eventDate") or "") <= hi: continue
        bins = []
        for m in e["markets"]:
            t = m["groupItemTitle"]; b_lo, b_hi = edges(t)
            bins.append(dict(title=t, lo=b_lo, hi=b_hi, cond=m["conditionId"], tokens=json.loads(m["clobTokenIds"]), won=json.loads(m["outcomePrices"])[0] in ("1", "1.0"),
                             rate=(m.get("feeSchedule") or {}).get("rate", 0) if m.get("feesEnabled") else 0, closed=m.get("closedTime")))
        out.append(dict(slug=e["slug"], city=e["seriesSlug"].replace("-daily-weather", ""), station=st.group(1), date=e["eventDate"], unit="F" if "Fahrenheit" in d else "C",
                        source=e["resolutionSource"], volume=float(e.get("volume") or 0), bins=sorted(bins, key=lambda b: b["lo"])))
    return out

def reports(ev, text):
    """Routine reports of the event's local date -> [(unix time, whole-degree value in the market's unit)] in time order."""
    y, mo, d = map(int, ev["date"].split("-")); tz = ZoneInfo(TZ[ev["station"]]); out = []
    for line in text.splitlines():
        m = re.search(r"\b" + ev["station"] + r" (\d\d)(\d\d)(\d\d)Z", line)
        if not m or line.startswith("SPECI"): continue
        day, hh, mm = map(int, m.groups()); t = None
        for back in (0, 1, -1):                                       # the report's month is the event's, or a neighbour at a month edge
            mo2, y2 = (mo - back - 1) % 12 + 1, y + (mo - back - 1) // 12
            try: c = dt.datetime(y2, mo2, day, hh, mm, tzinfo=dt.timezone.utc)
            except ValueError: continue
            if abs((c - dt.datetime(y, mo, d, 12, tzinfo=dt.timezone.utc)).days) < 5: t = c; break
        if not t or t.astimezone(tz).date() != dt.date(y, mo, d): continue
        body, _, rmk = line.partition(" RMK "); g = re.search(r"\bT([01])(\d{3})\d{4}\b", rmk); b = re.search(r" (M?\d\d)/(M?\d\d)?( |$)", body)
        c = (-1 if g.group(1) == "1" else 1) * int(g.group(2)) / 10 if g else int(b.group(1).replace("M", "-")) if b else None
        if c is not None: out.append((int(t.timestamp()), half_up(c * 9 / 5 + 32) if ev["unit"] == "F" else half_up(c), c))
    return sorted(set(out))

def tape(conds):
    rows, cursor = [], None
    for _ in range(120):
        j = get(DATA + "/trades", {"condition": ",".join(conds), "limit": 500, "takerOnly": "true", **({"cursor": cursor} if cursor else {})}) or {}
        d = j.get("data") or []; cursor = (j.get("pagination") or {}).get("next_cursor")
        rows += [[x["timestamp"], conds.index(x["condition_id"]), x["side"], x["outcome_index"], x["price"], x["size"],
                  hashlib.sha1(x["proxy_wallet"].encode()).hexdigest()[:10]] for x in d]
        if not d or not cursor or not (j.get("pagination") or {}).get("has_more"): return rows, True
    return rows, False

if MODE == "pull":
    evs = events("true", sys.argv[3], sys.argv[4]); os.makedirs(f"{OUT}/metar", exist_ok=True); os.makedirs(f"{OUT}/tape", exist_ok=True)
    json.dump(evs, open(f"{OUT}/events.json", "w")); print("events", len(evs), flush=True)
    def one(ev):
        f = f"{OUT}/metar/{ev['slug']}.txt"
        if not os.path.exists(f): open(f, "w").write(get(ev["source"], text=True) or "")
        f = f"{OUT}/tape/{ev['slug']}.json"
        if not os.path.exists(f): rows, done = tape([b["cond"] for b in ev["bins"]]); json.dump(dict(rows=rows, complete=done), open(f, "w"))
        return ev["slug"]
    with ThreadPoolExecutor(6) as ex:
        for i, _ in enumerate(ex.map(one, evs)):
            if i % 50 == 0: print("done", i, flush=True)

elif MODE == "report":
    evs = json.load(open(f"{OUT}/events.json")); P = []; pr = lambda *a: P.append(" ".join(str(x) for x in a))
    n_fill = usd_all = match = judged = incomplete = empty = 0; cert = []; late = []; hours = collections.defaultdict(list); peak_h = collections.Counter(); days = set()
    for ev in evs:
        rep = reports(ev, open(f"{OUT}/metar/{ev['slug']}.txt").read()); tp = json.load(open(f"{OUT}/tape/{ev['slug']}.json")); rows = sorted(tp["rows"])
        incomplete += not tp["complete"]; n_fill += len(rows); usd_all += sum(r[4] * r[5] for r in rows); bins = ev["bins"]; tz = ZoneInfo(TZ[ev["station"]])
        for b in bins: b["lo"], b["hi"] = edges(b["title"])
        if not rep: empty += 1; continue
        days.add(ev["date"]); run, dead, peak_t = -999, {}, None                      # dead[bin index] = time of the report that passed above it
        for t, v, _ in rep:
            if v > run:
                run, peak_t = v, t
                for i, b in enumerate(bins):
                    if b["hi"] < run: dead.setdefault(i, t)
        mine = next(i for i, b in enumerate(bins) if b["lo"] <= run <= b["hi"]); won = [i for i, b in enumerate(bins) if b["won"]]
        if won: judged += 1; match += won == [mine]
        if won != [mine]: pr("  settled differently from my reading:", ev["slug"], "my maximum", run, ev["unit"], "| settled bin", [bins[i]["title"] for i in won], "| reports", len(rep))
        peak_h[dt.datetime.fromtimestamp(peak_t, tz).hour] += 1; last = rep[-1][0]
        for t, i, side, oi, price, size, w in rows:
            py = price if oi == 0 else 1 - price; short = (side == "SELL") == (oi == 0); fee = bins[i]["rate"] * py * (1 - py)
            if i in dead and t >= dead[i]:                                            # the bin was already impossible when this fill printed
                cert.append(dict(ev=ev["slug"], city=ev["city"], lag=t - dead[i], py=py, size=size, short=short, edge=size * (py - fee), w=w, after_day=t > last + 3600))
            elif won == [mine] and i == mine and t > last + 600:                      # the day's last report is in: the winner is known
                late.append(dict(ev=ev["slug"], py=py, size=size, long=not short, edge=size * (1 - py - fee), w=w, lag=t - last))
        if won:
            for h in (13, 15, 16, 17, 19):                                            # the uncertain part: the bin holding the running maximum at h local
                y, mo, d = map(int, ev["date"].split("-")); T = dt.datetime(y, mo, d, h, tzinfo=tz).timestamp(); sofar = [v for t, v, _ in rep if t <= T]
                if not sofar: continue
                cur = next(i for i, b in enumerate(bins) if b["lo"] <= max(sofar) <= b["hi"]); f = [r for r in rows if r[1] == cur and T <= r[0] < T + 3600]
                side = lambda want: [(r[4] if r[3] == 0 else 1 - r[4], r[5]) for r in f if ((r[2] == "SELL") == (r[3] == 0)) == want]
                vw = lambda x: sum(p * q for p, q in x) / sum(q for _, q in x) if x else None
                hours[h].append(dict(stay=won == [cur], buy=vw(side(False)), sell=vw(side(True)), usd=sum(r[4] * r[5] for r in f), rate=bins[cur]["rate"], unit=ev["unit"]))
    nd = len(days)
    pr(f"SAMPLE events {len(evs)} cities {len({e['city'] for e in evs})} days {nd} ({min(days)}..{max(days)}) | taker fills {n_fill} ${usd_all:,.0f} = ${usd_all / nd:,.0f} a day"
       f" | tapes cut short {incomplete} | events with no reports {empty}")
    pr(f"SETTLED AS READ: my bin from the reports = the settled bin in {match} of {judged} events")
    pr("hour (local) of the report that set the day's maximum:", dict(sorted(peak_h.items())))
    def block(name, f, key):
        if not f: pr(name, "none"); return
        tot = sum(x[key] for x in f); by = collections.Counter(); bc = collections.Counter(); bw = collections.Counter()
        for x in f: by[x["ev"]] += x[key]; bw[x["w"]] += x[key]
        pr(f"{name}: fills {len(f)} shares {sum(x['size'] for x in f):,.0f} edge to the taker ${tot:,.0f} = ${tot / nd:,.0f} a day | events {len(by)}"
           f" | largest event {100 * max(by.values()) / tot:.0f}% | wallets {len(bw)}, largest wallet {100 * max(bw.values()) / tot:.0f}%, top 5 {100 * sum(sorted(bw.values())[-5:]) / tot:.0f}%")
    pr("\nCERTAIN PART: fills on a bin the running maximum had already passed (YES is worth 0)")
    a = [x for x in cert if x["short"] and x["py"] - x["edge"] / x["size"] < x["py"] and x["edge"] / x["size"] > 0.01]
    block("  taker sold YES / bought NO at more than 1c + fee above 0 (what a reader could have taken)", a, "edge")
    for lo, hi, lab in ((0, 120, "under 2 min"), (120, 600, "2-10 min"), (600, 3600, "10-60 min"), (3600, 1e9, "over 60 min")):
        g = [x for x in a if lo <= x["lag"] < hi]; pr(f"    {lab} after the report's time stamp: fills {len(g)} edge ${sum(x['edge'] for x in g):,.0f} median fill edge ${statistics.median([x['edge'] for x in g]) if g else 0:.2f}")
    for lo, hi in ((0.01, 0.05), (0.05, 0.2), (0.2, 0.5), (0.5, 1.01)):
        g = [x for x in a if lo <= x["py"] < hi]; pr(f"    YES price {lo}-{hi}: fills {len(g)} edge ${sum(x['edge'] for x in g):,.0f}")
    pr(f"    of which after the day's last report + 1 h: edge ${sum(x['edge'] for x in a if x['after_day']):,.0f}")
    b = [dict(x, edge=x["size"] * x["py"]) for x in cert if not x["short"] and x["py"] >= 0.01]
    block("  taker BOUGHT YES / sold NO on a dead bin at 1c or more (a resting seller's gain, not a taker's)", b, "edge")
    z = [x for x in cert if x["short"] and x["edge"] / x["size"] <= 0.01]
    pr(f"  taker sold YES / bought NO within 1c + fee of 0: fills {len(z)} shares {sum(x['size'] for x in z):,.0f}")
    pr("\nAFTER THE DAY'S LAST REPORT (+10 min): fills on the winning bin")
    block("  taker bought YES / sold NO more than 1c + fee under 1", [x for x in late if x["long"] and x["edge"] / x["size"] > 0.01], "edge")
    pr("\nUNCERTAIN PART: the bin holding the running maximum at the hour, and taker fills on it in the next 60 minutes")
    for h, rs in sorted(hours.items()):
        for unit in ("C", "F"):
            r = [x for x in rs if x["unit"] == unit]
            if not r: continue
            stay = sum(x["stay"] for x in r) / len(r); fee = lambda p, x: x["rate"] * p * (1 - p)
            bu = [x for x in r if x["buy"] is not None]; se = [x for x in r if x["sell"] is not None]
            pr(f"  {h}:00 {unit} events {len(r)} | that bin won {100 * stay:.0f}% | fills in the hour ${sum(x['usd'] for x in r):,.0f}"
               f" | buying it at the takers' buy price: n {len(bu)} paid {statistics.mean(x['buy'] for x in bu):.3f} won {statistics.mean(x['stay'] for x in bu):.3f}"
               f" result a share {statistics.mean(x['stay'] - x['buy'] - fee(x['buy'], x) for x in bu):+.3f}"
               f" | selling it at the takers' sell price: n {len(se)} got {statistics.mean(x['sell'] for x in se):.3f} won {statistics.mean(x['stay'] for x in se):.3f}"
               f" result a share {statistics.mean(x['sell'] - x['stay'] - fee(x['sell'], x) for x in se):+.3f}")
    open(f"{OUT}/report.txt", "w").write("\n".join(P) + "\n"); print("\n".join(P))

elif MODE == "live":
    now = dt.datetime.now(dt.timezone.utc); lo = (now - dt.timedelta(days=1)).strftime("%Y-%m-%d"); hi = (now + dt.timedelta(days=1)).strftime("%Y-%m-%d")
    P = [f"read at {now:%Y-%m-%d %H:%M}Z"]; tot = collections.Counter()
    for ev in events("false", lo, hi):
        tz = ZoneInfo(TZ[ev["station"]]); local = now.astimezone(tz)
        if local.strftime("%Y-%m-%d") != ev["date"]: continue
        rep = reports(ev, get(ev["source"], text=True) or "")
        if not rep: continue
        run = max(v for _, v, _ in rep); deadb = [b for b in ev["bins"] if b["hi"] < run]
        books = s.post(CLOB + "/books", json=[{"token_id": t} for b in deadb for t in b["tokens"]], timeout=60).json() if deadb else []
        bk = {x["asset_id"]: x for x in books}; bid_usd = ask_usd = edge = 0; best = []
        for b in deadb:
            y, n = bk.get(b["tokens"][0], {}), bk.get(b["tokens"][1], {})
            for o in y.get("bids", []):                                               # sell YES into a bid above 1c + fee
                p, q = float(o["price"]), float(o["size"]); e = p - b["rate"] * p * (1 - p)
                if e > 0.01: bid_usd += p * q; edge += e * q
            for o in n.get("asks", []):                                               # buy NO under 0.99 less the fee
                p, q = float(o["price"]), float(o["size"]); e = 1 - p - b["rate"] * p * (1 - p)
                if e > 0.01: ask_usd += p * q; edge += e * q
            yb = max([float(o["price"]) for o in y.get("bids", [])], default=0); na = min([float(o["price"]) for o in n.get("asks", [])], default=1)
            best.append(f"{b['title']}: YES bid {yb} NO ask {na}"); tot["books asked"] += 2; tot["books read"] += (b["tokens"][0] in bk) + (b["tokens"][1] in bk)
            tot["dead bins with any YES bid"] += yb > 0; tot["dead bins with any NO ask"] += na < 1
        tot["events"] += 1; tot["dead bins"] += len(deadb); tot["edge"] += edge; tot["bids"] += bid_usd; tot["asks"] += ask_usd
        P.append(f"{ev['city']} {local:%H:%M} local, last report {dt.datetime.fromtimestamp(rep[-1][0], tz):%H:%M}, running max {run}{ev['unit']}, dead bins {len(deadb)},"
                 f" takeable edge ${edge:.2f} (YES bids ${bid_usd:.0f}, NO asks ${ask_usd:.0f}) | nearest dead: {best[-1] if best else '-'}")
    P.append(f"TOTAL {dict(tot)}"); open(f"{OUT}/live.txt", "a").write("\n".join(P) + "\n\n"); print("\n".join(P))
