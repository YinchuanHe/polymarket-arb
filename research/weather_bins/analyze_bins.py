"""The cells of PLAN.txt. Usage: analyze_bins.py WORKDIR"""
import json,sys,math,statistics as st
from collections import defaultdict
S=sys.argv[1]
B=[m for m in json.load(open(S+'/trial19/bins.json')) if m['p'] is not None and m['T']-m['pt']<=3*3600]
A=json.load(open(S+'/weather_acct/all_tagged.json'))
print('bins with a price within 3 hours of the decision time',len(B),'events',len({m['event'] for m in B}),'dates',len({m['date'] for m in B}))
se=defaultdict(float)
for m in B: se[m['event']]+=m['p']
v=sorted(se.values()); print('sum of YES prices per event: median %.3f p10 %.3f p90 %.3f'%(v[len(v)//2],v[len(v)//10],v[9*len(v)//10]))
def cell(name,X,side='yes'):
    if not X: print(name,'none'); return
    # per-share edge of buying YES at p: won-p ; NO at 1-p: p-won ; per dollar: /cost
    by=defaultdict(lambda:[0.0,0.0])
    for m in X:
        e=(m['won']-m['p']) if side=='yes' else (m['p']-m['won']); c=m['p'] if side=='yes' else 1-m['p']
        by[m['date']][0]+=e; by[m['date']][1]+=c
    tot=sum(x[0] for x in by.values()); cost=sum(x[1] for x in by.values()); d=[x[0] for x in by.values()]
    t=tot/(st.pstdev(d)*math.sqrt(len(d))) if len(d)>1 and st.pstdev(d)>0 else 0
    print(f"{name:34s} bins {len(X):5d} avg price {sum(m['p'] for m in X)/len(X):.3f} YES won {sum(m['won'] for m in X)/len(X):.3f}  edge/share {100*tot/len(X):+5.1f}c  per dollar {100*tot/cost:+6.1f}%  t {t:+.1f}  dates up {sum(x>0 for x in d)}/{len(d)}")
print('Buying YES at the day-ahead price, all bins')
for lo,hi in ((.03,.08),(.08,.15),(.15,.25),(.25,.40),(.40,.70),(.70,.971)): cell(f'  YES {lo}-{hi}',[m for m in B if lo<=m['p']<hi])
print('Pooled: buying NO on bins priced 0.10-0.60')
P=[m for m in B if .10<=m['p']<=.60]; cell('  NO, all such bins',P,'no')
h=sorted({m['date'] for m in B}); half=set(h[:len(h)//2])
cell('  NO, first half of dates',[m for m in P if m['date'] in half],'no'); cell('  NO, second half',[m for m in P if m['date'] not in half],'no')
# selection test
bought=defaultdict(float); boughtY=defaultdict(float)
for t in A:
    if t['side']=='BUY' and t['outcome']=='No': bought[t['condition_id']]+=t['size']*t['price']
    if t['side']=='BUY' and t['outcome']=='Yes': boughtY[t['condition_id']]+=t['size']*t['price']
print('Selection: bins priced 0.10-0.60, by what the account did')
cell('  it bought NO',[m for m in P if bought[m['cid']]>0 and boughtY[m['cid']]==0],'no')
cell('  it bought YES',[m for m in P if boughtY[m['cid']]>0 and bought[m['cid']]==0],'no')
cell('  both',[m for m in P if boughtY[m['cid']]>0 and bought[m['cid']]>0],'no')
cell('  neither',[m for m in P if boughtY[m['cid']]==0 and bought[m['cid']]==0],'no')
for lo,hi in ((.10,.25),(.25,.40),(.40,.60)):
    cell(f'  {lo}-{hi} it bought NO',[m for m in P if lo<=m['p']<hi and bought[m['cid']]>0 and boughtY[m['cid']]==0],'no')
    cell(f'  {lo}-{hi} it did not buy NO',[m for m in P if lo<=m['p']<hi and not bought[m['cid']]>0],'no')
