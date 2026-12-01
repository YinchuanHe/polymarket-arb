"""Pull one block of contiguous hours from the PMXT order book archive and keep only a sample of markets.

Markets are chosen from the FIRST hour only (two-sided book, midpoint 0.12-0.88): 350 that traded at least
three times in that hour and 250 that traded less. The first hour is then left out of the study, so nothing
about later hours enters the choice. Per market one token (the smaller id) is the reference book; trades in
the other token are kept and flipped later. Output: <out>/<block>/{sel,ch,tr,bk}.parquet
"""
import sys, os, subprocess, duckdb
date, h0, n, out = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
block = f"{date}T{h0:02d}"; d = f"{out}/{block}"; os.makedirs(d, exist_ok=True)
if os.path.exists(f"{d}/done"): sys.exit(0)
con = duckdb.connect(f"{d}/work.duckdb"); con.sql("set threads=4"); con.sql("set memory_limit='10GB'")
raw = f"{out}/raw_{block}.parquet"
for k in range(n):
    hh = h0 + k
    url = f"https://r2v2.pmxt.dev/polymarket_orderbook_{date}T{hh:02d}.parquet"
    for attempt in range(4):
        r = subprocess.run(["curl", "-sS", "-m", "900", "-o", raw, "-w", "%{http_code} %{size_download}", url], capture_output=True, text=True)
        code, size = (r.stdout.split() + ["0", "0"])[:2]
        if code == "200" and int(size) > 50_000_000: break
    else:
        print(block, hh, "download failed", r.stdout, r.stderr[:100], flush=True); sys.exit(1)
    if k == 0:
        con.sql(f"""create or replace table sel as
            with q as (select market, asset_id, arg_max(best_bid, timestamp) bb, arg_max(best_ask, timestamp) ba, count(*) n
                       from '{raw}' where event_type = 'price_change' group by 1, 2),
                 a as (select market, min(asset_id) a from q group by 1),
                 t as (select market, count(*) trades from '{raw}' where event_type = 'last_trade_price' group by 1),
                 c as (select q.market, a.a, q.bb, q.ba, q.n, coalesce(t.trades, 0) trades
                       from q join a on q.market = a.market and q.asset_id = a.a left join t on t.market = q.market
                       where q.bb > 0 and q.ba > q.bb and (q.bb + q.ba) / 2 between 0.12 and 0.88 and q.n >= 20)
            (select *, 'active' grp from c where trades >= 3 order by hash(market) limit 350)
            union all
            (select *, 'quiet' grp from c where trades < 3 order by hash(market) limit 250)""")
        con.sql("create or replace table ch (ts bigint, market varchar, price double, size double, side varchar, bb double, ba double)")
        con.sql("create or replace table tr (ts bigint, market varchar, is_a boolean, price double, size double, side varchar)")
        con.sql("create or replace table bk (ts bigint, market varchar, bids varchar, asks varchar)")
    con.sql(f"""insert into ch select epoch_ms(f.timestamp), decode(f.market), f.price::double, f.size::double, f.side, f.best_bid::double, f.best_ask::double
                from '{raw}' f join sel s on f.market = s.market and f.asset_id = s.a where f.event_type = 'price_change'""")
    con.sql(f"""insert into tr select epoch_ms(f.timestamp), decode(f.market), f.asset_id = s.a, f.price::double, f.size::double, f.side
                from '{raw}' f join sel s on f.market = s.market where f.event_type = 'last_trade_price'""")
    con.sql(f"""insert into bk select epoch_ms(f.timestamp), decode(f.market), f.bids, f.asks
                from '{raw}' f join sel s on f.market = s.market and f.asset_id = s.a where f.event_type = 'book'""")
    print(block, f"hour {hh:02d}: changes", con.sql("select count(*) from ch").fetchall()[0][0], "trades", con.sql("select count(*) from tr").fetchall()[0][0], flush=True)
    os.remove(raw)
con.sql(f"copy (select decode(market) market, a, bb, ba, n, trades, grp from sel) to '{d}/sel.parquet' (format parquet)")
for t in ("ch", "tr", "bk"):
    con.sql(f"copy (select * from {t} order by market, ts) to '{d}/{t}.parquet' (format parquet)")
con.close(); os.remove(f"{d}/work.duckdb"); open(f"{d}/done", "w").write("ok")
print(block, "done", flush=True)
