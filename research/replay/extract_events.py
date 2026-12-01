"""Pull complete multi-outcome (NegRisk) events for one block of contiguous hours from the PMXT archive.

Events are chosen from the first hour only: NegRisk, 3-30 outcomes with a live book, at least 5 trades in
that hour, more than 24h from their end date at the end of the block. Up to 60 per block. For every outcome
the YES token is the reference book; trades in the NO token are kept and flipped later.
Output: <out>/<block>/{events.json, ch,tr,bk .parquet}
"""
import sys, os, json, subprocess, time, hashlib
from datetime import datetime, timezone, timedelta
import duckdb, requests
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.paper import _when
date, h0, n, out = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
block = f"{date}T{h0:02d}"; d = f"{out}/{block}"; os.makedirs(d, exist_ok=True)
if os.path.exists(f"{d}/done"): sys.exit(0)
t_start = datetime.strptime(block, '%Y-%m-%dT%H').replace(tzinfo=timezone.utc); t_end = t_start + timedelta(hours=n)
con = duckdb.connect(f"{d}/work.duckdb"); con.sql("set threads=4"); con.sql("set memory_limit='10GB'")
raw = f"{out}/raw_{block}.parquet"
ses = requests.Session(); ses.headers['User-Agent'] = 'pmarb-scanner/0.1'
def gamma(path, params):
    for a in range(5):
        try:
            r = ses.get('https://gamma-api.polymarket.com' + path, params=params, timeout=30)
            if r.status_code == 200: return r.json()
        except Exception: pass
        time.sleep(2 + a)
    return []
def fetch(hh):
    url = f"https://r2v2.pmxt.dev/polymarket_orderbook_{date}T{hh:02d}.parquet"
    for attempt in range(4):
        r = subprocess.run(["curl", "-sS", "-m", "900", "-o", raw, "-w", "%{http_code} %{size_download}", url], capture_output=True, text=True)
        code, size = (r.stdout.split() + ["0", "0"])[:2]
        if code == "200" and int(size) > 50_000_000: return
    print(block, hh, "download failed", flush=True); sys.exit(1)
for k in range(n):
    fetch(h0 + k)
    if k == 0:
        traded = dict(con.sql(f"select decode(market), count(*) from '{raw}' where event_type = 'last_trade_price' group by 1").fetchall())
        alive = {r[0] for r in con.sql(f"select distinct asset_id from '{raw}' where event_type = 'price_change' and best_bid > 0 and best_ask > best_bid").fetchall()}
        ids = sorted(traded); ev_ids = set()
        for i in range(0, len(ids), 40):
            for closed in ('true', 'false'):
                for m in gamma('/markets', [('condition_ids', c) for c in ids[i:i + 40]] + [('closed', closed), ('limit', 100)]):
                    if m.get('negRisk') and m.get('events'): ev_ids.add(str(m['events'][0]['id']))
        ev_ids = sorted(ev_ids, key=lambda x: hashlib.md5(x.encode()).hexdigest())
        print(block, 'traded markets', len(ids), 'negRisk events', len(ev_ids), flush=True)
        events = []
        for i in range(0, len(ev_ids), 20):
            if len(events) >= 60: break
            for e in gamma('/events', [('id', x) for x in ev_ids[i:i + 20]] + [('limit', 50)]):
                try: end = _when(e['endDate'])
                except Exception: continue
                if end - t_end < timedelta(hours=24): continue
                members = []
                for m in e.get('markets') or []:
                    try:
                        toks = json.loads(m.get('clobTokenIds') or '[]'); created = _when(m['createdAt'][:19] + 'Z')
                        closed_at = _when(m['closedTime']) if m.get('closedTime') else None
                        prices = json.loads(m.get('outcomePrices') or '[]')
                    except Exception:
                        continue
                    if len(toks) != 2 or created > t_start or (closed_at and closed_at < t_end): continue
                    payoff = float(prices[0]) if m.get('closed') and len(prices) == 2 and sorted(float(x) for x in prices) == [0.0, 1.0] else None
                    members.append(dict(cid=m['conditionId'], yes=toks[0], title=m.get('groupItemTitle') or '', payoff=payoff, book=toks[0] in alive,
                                        fee=float((m.get('feeSchedule') or {}).get('rate') or 0) if m.get('feesEnabled') else 0.0))
                quoted = [m for m in members if m['book']]
                if not 3 <= len(quoted) <= 30 or sum(traded.get(m['cid'], 0) for m in quoted) < 5: continue
                events.append(dict(id=str(e['id']), slug=e.get('slug'), end=e['endDate'], aug=bool(e.get('negRiskAugmented')), members=members))
                if len(events) >= 60: break
        json.dump(events, open(f"{d}/events.json", 'w'))
        print(block, 'events selected', len(events), 'outcomes quoted', sum(sum(m['book'] for m in e['members']) for e in events), flush=True)
        con.sql("create or replace table sel (market varchar, a varchar)")
        con.executemany("insert into sel values (?, ?)", [(m['cid'], m['yes']) for e in events for m in e['members'] if m['book']])
        con.sql("create or replace table ch (ts bigint, market varchar, price double, size double, side varchar, bb double, ba double)")
        con.sql("create or replace table tr (ts bigint, market varchar, is_a boolean, price double, size double, side varchar)")
        con.sql("create or replace table bk (ts bigint, market varchar, bids varchar, asks varchar)")
    con.sql(f"""insert into ch select epoch_ms(f.timestamp), s.market, f.price::double, f.size::double, f.side, f.best_bid::double, f.best_ask::double
                from '{raw}' f join sel s on decode(f.market) = s.market and f.asset_id = s.a where f.event_type = 'price_change'""")
    con.sql(f"""insert into tr select epoch_ms(f.timestamp), s.market, f.asset_id = s.a, f.price::double, f.size::double, f.side
                from '{raw}' f join sel s on decode(f.market) = s.market where f.event_type = 'last_trade_price'""")
    con.sql(f"""insert into bk select epoch_ms(f.timestamp), s.market, f.bids, f.asks
                from '{raw}' f join sel s on decode(f.market) = s.market and f.asset_id = s.a where f.event_type = 'book'""")
    print(block, f"hour {h0 + k:02d}: changes", con.sql("select count(*) from ch").fetchall()[0][0], "trades", con.sql("select count(*) from tr").fetchall()[0][0], flush=True)
    os.remove(raw)
for t in ("ch", "tr", "bk"):
    con.sql(f"copy (select * from {t} order by market, ts) to '{d}/{t}.parquet' (format parquet)")
con.close(); os.remove(f"{d}/work.duckdb"); open(f"{d}/done", "w").write("ok")
print(block, "done", flush=True)
