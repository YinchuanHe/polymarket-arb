"""Replay the paper trader's quoting rules against real historical order books and trades.

For each sampled market, every 20 seconds: apply the trades since the last poll to the resting orders
(queue first, as in pmarb.paper), fill anything the book has moved past, apply the cooldown rule, then
re-quote. Each strategy is run on its own and is position-blind: every fill is scored by where the
midpoint went afterwards (1, 10 and 60 minutes), which is what a fill costs or earns before rewards.

Strategies: 'spread' = the deployed rule (join the best prices, step inside wide spreads), 'join' = always
join the best prices, 'inside' = only the quotes of 'spread' that are first in line inside the spread,
'thinq' = 'spread' but joining only behind less than $100 of resting size, 'farm_Nc' = minimum-size quotes N cents back from the midpoint (2.7c is the farm's
60% of a 4.5c reward range). The first hour of a block chose the markets and is not traded.
"""
import sys, json, math, bisect
from collections import defaultdict
import duckdb, numpy as np
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.orders import Order, apply_trades, crossed_fill
from pmarb.strategy import Config, desired_quotes

block_dir, out_path = sys.argv[1], sys.argv[2]
con = duckdb.connect()
sel = con.sql(f"select market, grp from '{block_dir}/sel.parquet'").fetchall()
POLL, COOL, HOUR = 20_000, 600_000, 3_600_000
CFG = Config()
FARM_DEPTHS = (0.01, 0.02, 0.027, 0.04)
FARM_SHARES = 50.0
STRATS = ['spread', 'join', 'inside', 'thinq'] + [f'farm_{d*100:.1f}c' for d in FARM_DEPTHS]

def run_market(mk, grp):
    ch = con.sql(f"select ts, price, size, side, bb, ba from '{block_dir}/ch.parquet' where market = '{mk}' order by ts").fetchnumpy()
    tr = con.sql(f"select ts, is_a, price, size, side from '{block_dir}/tr.parquet' where market = '{mk}' order by ts").fetchnumpy()
    bk = con.sql(f"select ts, bids, asks from '{block_dir}/bk.parquet' where market = '{mk}' order by ts").fetchall()
    if len(ch['ts']) < 50: return None
    cts, bb, ba = ch['ts'], ch['bb'], ch['ba']
    # level sizes over time: (side, price in 1e-4) -> times, sizes
    lv = defaultdict(lambda: ([], []))
    ev = [(int(t), 1 if s == 'BUY' else -1, int(round(p * 10000)), float(z)) for t, p, z, s in zip(cts, ch['price'], ch['size'], ch['side'])]
    for t, bids, asks in bk:
        for sd, js in ((1, bids), (-1, asks)):
            for p, z in json.loads(js or '[]'):
                ev.append((int(t), sd, int(round(float(p) * 10000)), float(z)))
    ev.sort()
    for t, sd, p, z in ev:
        a = lv[(sd, p)]; a[0].append(t); a[1].append(z)
    def size_at(sd, price, t):
        a = lv.get((sd, int(round(price * 10000))))
        if not a: return 0.0
        i = bisect.bisect_right(a[0], t) - 1
        return a[1][i] if i >= 0 else 0.0
    # trades in reference-token terms: (ts, price, direction, shares, cash)
    trades = []
    for t, is_a, p, z, s in zip(tr['ts'], tr['is_a'], tr['price'], tr['size'], tr['side']):
        d = 1 if s == 'BUY' else -1
        if not is_a: p, d = 1 - p, -d
        trades.append((int(t), float(p), d, float(z), float(p) * float(z)))
    tts = [x[0] for x in trades]
    prices = np.concatenate([bb[bb > 0], ba[ba > 0]])
    tick = 0.001 if np.any(np.abs(np.round(prices * 1000) - np.round(prices * 100) * 10) > 1e-6) else 0.01
    def bbo(t):
        i = np.searchsorted(cts, t, 'right') - 1
        return (float(bb[i]), float(ba[i])) if i >= 0 else (0.0, 0.0)
    def mid_at(t):
        b, a = bbo(t)
        return (b + a) / 2 if b > 0 and a > b else None
    t0 = int(cts[0]) // HOUR * HOUR + HOUR  # skip the selection hour
    t_end = int(cts[-1])
    fills = []; quoted = {s: 0 for s in STRATS}; state = {s: dict(orders={}, cool=0) for s in STRATS}
    last_mid, last_i = None, bisect.bisect_right(tts, t0)
    for t in range(t0, t_end, POLL):
        b, a = bbo(t)
        i = bisect.bisect_right(tts, t)
        new = trades[last_i:i]; last_i = i
        ok = b > 0 and a > b
        mid = (b + a) / 2 if ok else None
        big = any(c >= CFG.big_trade_usd for *_, c in new)
        fast = ok and last_mid is not None and abs(mid - last_mid) >= CFG.fast_move
        bs, as_ = (size_at(1, b, t), size_at(-1, a, t)) if ok else (0.0, 0.0)
        for name in STRATS:
            st = state[name]
            for side, o in list(st['orders'].items()):
                got = [(apply_trades(o, [(ts // 1000, p, d, z, c) for ts, p, d, z, c in new]), 'tape')]
                if ok: got.append((crossed_fill(o, b, bs, a, as_), 'book'))
                for shares, via in got:
                    if shares > 0: fills.append((name, t, side, o.price, shares, via))
                if o.size <= 1e-9: del st['orders'][side]
            if big or fast: st['cool'] = t + COOL
            if not ok or t < st['cool']:
                st['orders'] = {}; continue
            if not name.startswith('farm'):
                cfg = Config(improve=False) if name == 'join' else CFG
                want = desired_quotes(b, bs, a, as_, 0.0, cfg, 5.0, tick)
                if name == 'inside':  # only quotes that step inside the spread and are first in line
                    want = {k: v for k, v in want.items() if v[2] <= 1e-9}
                elif name == 'thinq':  # also join, but only behind less than $100 of resting size
                    want = {k: v for k, v in want.items() if v[2] * (v[0] if k == 'bid' else 1 - v[0]) <= 100}
            else:
                d = float(name[5:-1]) / 100; want = {}
                if 0.10 <= mid <= 0.90:
                    steps = max(1, round(d / tick))
                    pb = round(math.floor(mid / tick + 1e-9) * tick - (steps - 1) * tick, 6)
                    pa = round(math.ceil(mid / tick - 1e-9) * tick + (steps - 1) * tick, 6)
                    if abs(pb - mid) < 1e-9: pb = round(pb - tick, 6)
                    if abs(pa - mid) < 1e-9: pa = round(pa + tick, 6)
                    if 0 < pb < 1: want['bid'] = (pb, FARM_SHARES, size_at(1, pb, t))
                    if 0 < pa < 1: want['ask'] = (pa, FARM_SHARES, size_at(-1, pa, t))
            if want: quoted[name] += 1
            best = {'bid': b, 'ask': a}
            for side in ('bid', 'ask'):
                have = st['orders'].get(side)
                if side not in want:
                    st['orders'].pop(side, None); continue
                price, size, queue = want[side]
                if name.startswith('farm'):
                    keep = have is not None and abs(have.price - price) <= 0.25 * (float(name[5:-1]) / 100 / 0.6) + 1e-9
                else:
                    first = have is not None and have.queue <= 1e-9 and abs(have.price - best[side]) <= 1e-9
                    keep = have is not None and (abs(have.price - price) <= 1e-9 or first)
                if not keep: st['orders'][side] = Order(side, price, size, queue, t // 1000)
        if ok: last_mid = mid
    rows = []
    for name, t, side, price, shares, via in fills:
        sign = 1 if side == 'bid' else -1
        m0 = mid_at(t)
        marks = []
        for h in (60_000, 600_000, 3_600_000):
            m = mid_at(t + h) if t + h <= t_end else None
            marks.append(None if m is None else sign * (m - price))
        rows.append(dict(market=mk, grp=grp, strat=name, t=t, side=side, price=price, shares=shares, via=via,
                         at_fill=None if m0 is None else sign * (m0 - price), m1=marks[0], m10=marks[1], m60=marks[2]))
    return dict(market=mk, grp=grp, tick=tick, hours=(t_end - t0) / HOUR, quoted={s: quoted[s] * POLL / HOUR for s in STRATS},
                n_trades=len(trades), usd=sum(x[4] for x in trades), fills=rows)

n = 0
with open(out_path, 'w') as f:
    for mk, grp in sel:
        try:
            r = run_market(mk, grp)
        except Exception as e:
            print('market failed', mk[:12], repr(e)[:120], flush=True); continue
        if r: f.write(json.dumps(r) + '\n'); n += 1
        if n % 100 == 0 and r: print(block_dir.split('/')[-1], 'markets', n, flush=True)
print('done', block_dir, n, flush=True)
