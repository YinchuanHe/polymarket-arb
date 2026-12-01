"""Summary of the complete-set market maker replay. One observation = one event over one block (about 6 hours)."""
import json, glob, math, statistics
rows = []
for f in sorted(glob.glob('simneg/*.jsonl')):
    for l in open(f):
        r = json.loads(l); r['block'] = f.split('/')[-1][:-6]; rows.append(r)
V = list(rows[0]['res'])
def summarise(sel, title):
    if len(sel) < 8: return
    days = sum(r['hours'] for r in sel) / 24
    print(f"\n{title}: {len(sel)} event-blocks ({days:.0f} event-days), median {statistics.median(r['n'] for r in sel):.0f} outcomes, median sum of asks {statistics.median(r['sum_ask0'] for r in sel):.3f}, of bids {statistics.median(r['sum_bid0'] for r in sel):.3f}")
    print(f"{'variant':<12} {'fills':>6} {'$ traded':>9} {'sets done':>9} | {'P&L at mid':>10} {'(se)':>6} {'won':>4} | {'if closed out':>13} | {'at resolution':>13} {'(se)':>6} {'n':>4} | {'per event-day':>13} {'peak capital':>12}")
    for v in V:
        x = [r['res'][v] for r in sel]
        mid = [a['pnl_mid'] for a in x]; liq = [a['pnl_liq'] for a in x]; res = [a['pnl_res'] for a in x if a['pnl_res'] is not None]
        se = lambda z: statistics.stdev(z) * math.sqrt(len(z)) if len(z) > 1 else 0  # error of the SUM
        traded = sum(a['sold'] + a['bought'] for a in x)
        print(f"{v:<12} {sum(a['fills_ask'] + a['fills_bid'] for a in x):>6} {traded:>9,.0f} {sum(a['complete'] for a in x):>9.0f} | {sum(mid):>+10.2f} {se(mid):>6.1f} {100*sum(m > 0 for m in mid)/len(mid):>3.0f}% | {sum(liq):>+13.2f} | {sum(res):>+13.2f} {se(res):>6.1f} {len(res):>4} | {sum(mid)/days:>+13.2f} {statistics.median(a['peak'] for a in x):>12.0f}")
summarise(rows, 'ALL EVENTS')
full = [r for r in rows if r['unquoted'] == 0]
summarise(full, 'EVENTS WHERE EVERY OUTCOME HAD A LIVE BOOK (complete sets possible)')
summarise([r for r in rows if r['unquoted'] > 0], 'EVENTS WITH OUTCOMES THAT COULD NOT BE QUOTED')
us = sorted(r['usd'] / r['hours'] for r in full); cut = us[len(us) // 2]
summarise([r for r in full if r['usd'] / r['hours'] > cut], f'  complete events, busier half (> ${cut:.0f} traded per hour)')
summarise([r for r in full if r['usd'] / r['hours'] <= cut], '  complete events, quieter half')
summarise([r for r in full if r['sum_ask0'] >= 1.04], '  complete events, sum of asks 1.04 or more at the start')
print('\nBY BLOCK (complete events): P&L at mid and at resolution')
for b in sorted({r['block'] for r in rows}):
    sel = [r for r in full if r['block'] == b]
    print(f"  {b}: {len(sel):>3} events | " + ' | '.join(f"{v} {sum(r['res'][v]['pnl_mid'] for r in sel):+7.2f} / {sum(r['res'][v]['pnl_res'] for r in sel if r['res'][v]['pnl_res'] is not None):+8.2f}" for v in ('sell_join', 'sell_inside', 'both_inside')))
