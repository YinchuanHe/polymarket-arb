"""Replay a complete-set market maker on multi-outcome (NegRisk) events against real historical books.

One YES share of every outcome can be minted for $1 and is worth exactly $1 at resolution, so selling
every outcome for more than $1 in total locks in the difference. The maker rests 20-share offers on every
outcome with a live book (and, in the two-sided variants, bids as well), and never lets one outcome get
more than 60 shares ahead of the least-sold one. Fill rules, 20-second polling and cooldowns are the paper
trader's. Position-aware: the result is the dollar P&L of the whole book of one event over the block,
with what is left over valued three ways (midpoint, bid, and what it actually paid at resolution).
"""
import sys, json, bisect
from collections import defaultdict
import duckdb, numpy as np
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.orders import Order, apply_trades, crossed_fill
from pmarb.strategy import Config, desired_quotes

block_dir, out_path = sys.argv[1], sys.argv[2]
con = duckdb.connect()
POLL, COOL, HOUR = 20_000, 600_000, 3_600_000
SIZE, CAP = 20.0, 60.0
BASE = dict(mid_band=(0.0, 1.0), max_spread=0.05)
VARIANTS = {'sell_join': (False, Config(improve=False, **BASE)), 'sell_inside': (False, Config(**BASE)),
            'both_join': (True, Config(improve=False, **BASE)), 'both_inside': (True, Config(**BASE))}
CFG = Config()

def load(cid):
    ch = con.sql(f"select ts, price, size, side, bb, ba from '{block_dir}/ch.parquet' where market = '{cid}' order by ts").fetchnumpy()
    tr = con.sql(f"select ts, is_a, price, size, side from '{block_dir}/tr.parquet' where market = '{cid}' order by ts").fetchnumpy()
    bk = con.sql(f"select ts, bids, asks from '{block_dir}/bk.parquet' where market = '{cid}' order by ts").fetchall()
    if len(ch['ts']) < 20: return None
    lv = defaultdict(lambda: ([], []))
    ev = [(int(t), 1 if s == 'BUY' else -1, int(round(p * 10000)), float(z)) for t, p, z, s in zip(ch['ts'], ch['price'], ch['size'], ch['side'])]
    for t, bids, asks in bk:
        for sd, js in ((1, bids), (-1, asks)):
            for p, z in json.loads(js or '[]'): ev.append((int(t), sd, int(round(float(p) * 10000)), float(z)))
    ev.sort()
    for t, sd, p, z in ev:
        a = lv[(sd, p)]; a[0].append(t); a[1].append(z)
    trades = []
    for t, is_a, p, z, s in zip(tr['ts'], tr['is_a'], tr['price'], tr['size'], tr['side']):
        d = 1 if s == 'BUY' else -1
        if not is_a: p, d = 1 - p, -d
        trades.append((int(t) // 1000, float(p), d, float(z), float(p) * float(z)))
    prices = np.concatenate([ch['bb'][ch['bb'] > 0], ch['ba'][ch['ba'] > 0]])
    tick = 0.001 if len(prices) and np.any(np.abs(np.round(prices * 1000) - np.round(prices * 100) * 10) > 1e-6) else 0.01
    return dict(cts=ch['ts'], bb=ch['bb'], ba=ch['ba'], lv=lv, trades=trades, tts=np.array([int(t) for t in tr['ts']], dtype=np.int64), tick=tick)

def size_at(lv, sd, price, t):
    a = lv.get((sd, int(round(price * 10000))))
    if not a: return 0.0
    i = bisect.bisect_right(a[0], t) - 1
    return a[1][i] if i >= 0 else 0.0

def run_event(e):
    quoted = [m for m in e['members'] if m['book']]
    data = [load(m['cid']) for m in quoted]
    if any(d is None for d in data): return None
    n = len(quoted)
    t_first = min(int(d['cts'][0]) for d in data); t_last = max(int(d['cts'][-1]) for d in data)
    t0 = t_first // HOUR * HOUR + HOUR
    grid = np.arange(t0, t_last, POLL, dtype=np.int64)
    if len(grid) < 100: return None
    B, A, TI = [], [], []
    for d in data:
        idx = np.searchsorted(d['cts'], grid, 'right') - 1
        B.append(np.where(idx >= 0, d['bb'][np.maximum(idx, 0)], 0.0)); A.append(np.where(idx >= 0, d['ba'][np.maximum(idx, 0)], 0.0))
        TI.append(np.searchsorted(d['tts'], grid, 'right'))
    st = {v: dict(orders=[{} for _ in range(n)], net=[0.0] * n, cash=0.0, cool=[0] * n, key=[None] * n, dirty=True, fills=[0, 0], sold=0.0, bought=0.0, peak=0.0)
          for v in VARIANTS}
    last_mid = [None] * n
    for g, t in enumerate(grid):
        t = int(t)
        for i in range(n):
            d = data[i]; b, a = float(B[i][g]), float(A[i][g])
            ok = 0 < a < 1 and a > b >= 0
            lo = TI[i][g - 1] if g else np.searchsorted(d['tts'], t0, 'right')
            new = d['trades'][lo:TI[i][g]]
            mid = (b + a) / 2 if ok else None
            big = any(c >= CFG.big_trade_usd for *_, c in new)
            fast = ok and last_mid[i] is not None and abs(mid - last_mid[i]) >= CFG.fast_move
            if ok: last_mid[i] = mid
            bs = as_ = None
            for v, (two_sided, cfg) in VARIANTS.items():
                s = st[v]; orders = s['orders'][i]
                if orders and (new or ok):
                    if bs is None and ok: bs, as_ = size_at(d['lv'], 1, b, t), size_at(d['lv'], -1, a, t)
                    for side, o in list(orders.items()):
                        got = apply_trades(o, new) if new else 0.0
                        if ok and b > 0: got += crossed_fill(o, b, bs, a, as_)
                        if got > 0:
                            if side == 'ask': s['net'][i] += got; s['cash'] += got * o.price; s['fills'][0] += 1; s['sold'] += got * o.price
                            else: s['net'][i] -= got; s['cash'] -= got * o.price; s['fills'][1] += 1; s['bought'] += got * o.price
                            s['dirty'] = True
                        if o.size <= 1e-9: del orders[side]
                if big or fast: s['cool'][i] = t + COOL
                cooling = t < s['cool'][i]
                key = (b, a, cooling, ok)
                if not s['dirty'] and not new and s['key'][i] == key: continue
                s['key'][i] = key
                if not ok or cooling:
                    orders.clear(); continue
                if bs is None: bs, as_ = size_at(d['lv'], 1, b, t), size_at(d['lv'], -1, a, t)
                want = desired_quotes(b, bs, a, as_, 0.0, cfg, 5.0, d['tick']) if b > 0 else ({'ask': (a, SIZE, as_)} if a <= cfg.max_spread else {})
                lo_n, hi_n = min(s['net']), max(s['net'])
                if 'ask' in want and s['net'][i] + SIZE - lo_n > CAP: del want['ask']
                if 'bid' in want and (not two_sided or b <= 0 or hi_n - (s['net'][i] - SIZE) > CAP): del want['bid']
                best = {'bid': b, 'ask': a}
                for side in ('bid', 'ask'):
                    have = orders.get(side)
                    if side not in want:
                        orders.pop(side, None); continue
                    price, _, queue = want[side]
                    first = have is not None and have.queue <= 1e-9 and abs(have.price - best[side]) <= 1e-9
                    if not (have is not None and (abs(have.price - price) <= 1e-9 or first)):
                        orders[side] = Order(side, price, SIZE, queue, t // 1000)
        for v in VARIANTS:
            s = st[v]; s['dirty'] = False
            need = max(max(s['net']), 0.0) - s['cash']
            if need > s['peak']: s['peak'] = need
    # value what is left
    g = len(grid) - 1
    bid = [float(B[i][g]) for i in range(n)]; ask = [float(A[i][g]) for i in range(n)]
    mid = [(bid[i] + ask[i]) / 2 if 0 < ask[i] < 1 and ask[i] > bid[i] else bid[i] for i in range(n)]
    unq = [m for m in e['members'] if not m['book']]
    payoffs = [m['payoff'] for m in quoted]; resolved = all(p is not None for p in payoffs)
    out = dict(event=e['id'], slug=e['slug'], n=n, unquoted=len(unq), hours=len(grid) * POLL / HOUR,
               sum_bid0=sum(float(B[i][0]) for i in range(n)), sum_ask0=sum(float(A[i][0]) for i in range(n)),
               trades=sum(len(d['trades']) for d in data), usd=sum(c for d in data for *_, c in d['trades']), res={})
    for v in VARIANTS:
        s = st[v]; net = s['net']  # net[i] > 0: YES shares of outcome i sold short (the same as holding NO)
        # Complete sets settle at exactly $1; only possible when every outcome of the event could be traded.
        c = 0.0 if unq else min(net)
        rest = [x - c for x in net]
        pnl_mid = s['cash'] - c - sum(rest[i] * mid[i] for i in range(n))
        pnl_liq = s['cash'] - c - sum(rest[i] * (ask[i] if rest[i] > 0 else bid[i]) for i in range(n))  # buy shorts back at the ask, sell longs at the bid
        pnl_res = s['cash'] - sum(net[i] * payoffs[i] for i in range(n)) if resolved else None
        out['res'][v] = dict(fills_ask=s['fills'][0], fills_bid=s['fills'][1], sold=s['sold'], bought=s['bought'], complete=max(c, 0.0),
                             pnl_mid=pnl_mid, pnl_liq=pnl_liq, pnl_res=pnl_res, peak=s['peak'], open=sum(abs(x) for x in rest))
    return out

events = json.load(open(f'{block_dir}/events.json')); k = 0
with open(out_path, 'w') as f:
    for e in events:
        try: r = run_event(e)
        except Exception as ex:
            print('event failed', e['slug'][:40], repr(ex)[:160], flush=True); continue
        if r: f.write(json.dumps(r) + '\n'); k += 1
print('done', block_dir, k, 'of', len(events), flush=True)
