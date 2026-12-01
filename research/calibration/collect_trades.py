"""Taker trades for the resolved markets already listed by collect.py (last 7 days before each closed).
One JSON line per market: cid plus [(ts, YES price, taker direction in YES terms, shares)]. Re-runnable."""
import sys, json, time
from pathlib import Path
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2]))  # repository root
from pmarb.api import Api
from pmarb.markout import normalize
src, out = Path(sys.argv[1]), Path(sys.argv[2])
api = Api(pause=0.05)
done = {json.loads(l)['cid'] for l in out.read_text().splitlines() if l.strip()} if out.exists() else set()
n = 0
with out.open('a') as f:
    for line in src.read_text().splitlines():
        if not line.strip(): continue
        r = json.loads(line)
        if r['cid'] in done: continue
        try:
            raw = api.taker_trades(r['cid'], r['close'] - 7 * 86400, max_pages=6)
        except Exception as e:
            print('skip', r['slug'][:40], str(e)[:60], flush=True); continue
        tr = [(t, round(p, 4), d, round(sh, 2)) for t, p, d, sh, _ in normalize(raw)]
        f.write(json.dumps({'cid': r['cid'], 'n_raw': len(raw), 'trades': tr}) + '\n'); f.flush(); n += 1
        if n % 200 == 0: print('markets', n, flush=True)
print('done', n, flush=True)
