"""Profit of every fill against how its market resolved, by maker and taker, side, price, lead time and month. Usage: analyze_account.py WORKDIR"""
import json,sys,time,re,math,calendar,statistics as st
from collections import Counter,defaultdict
W=sys.argv[1]+'/weather_acct/'
A=json.load(open(W+'all_tagged.json')); O=json.load(open(W+'outcomes.json'))
pay={}
for c,v in O.items():
    try: p=[float(x) for x in json.loads(v['prices'])]
    except Exception: continue
    if v['closed'] and sorted(p)==[0.0,1.0]: pay[c]=p
A=[t for t in A if 'temperature' in t['title'].lower()]
R=[]  # (trade, pnl vs resolution, usd)
skipped=0
for t in A:
    if t['condition_id'] not in pay: skipped+=1; continue
    po=pay[t['condition_id']][t['outcome_index']]
    pnl=t['size']*(po-t['price']) if t['side']=='BUY' else t['size']*(t['price']-po)
    R.append((t,pnl,t['size']*t['price'],po))
print('temperature fills',len(A),'unresolved or missing',skipped)
M={m:i+1 for i,m in enumerate('january february march april may june july august september october november december'.split())}
def evday(t):
    m=re.search(r'on-([a-z]+)-(\d+)-(\d{4})',t['event_slug'] or '')
    return (int(m.group(3)),M[m.group(1)],int(m.group(2))) if m and m.group(1) in M else None
def summ(name,X):
    if not X: return
    usd=sum(r[2] for r in X); pnl=sum(r[1] for r in X)
    ev=defaultdict(float); dy=defaultdict(float)
    for t,p,c,po in X: ev[t['event_slug']]+=p; dy[evday(t)]+=p
    se=st.pstdev(ev.values())*math.sqrt(len(ev)) if len(ev)>1 else 0
    sd=st.pstdev(dy.values())*math.sqrt(len(dy)) if len(dy)>1 else 0
    print(f"{name:30s} fills {len(X):6d} usd {usd:9.0f} pnl {pnl:+9.0f} = {100*pnl/usd:+6.1f}%  t(event) {pnl/se if se else 0:+5.1f} t(day) {pnl/sd if sd else 0:+5.1f} days {len(dy)}")
summ('all fills',R)
for tk,nm in ((False,'maker'),(True,'taker')):
    X=[r for r in R if r[0]['taker']==tk]; summ(nm,X)
    for side,out in (('BUY','Yes'),('BUY','No'),('SELL','Yes'),('SELL','No')): summ(f'  {nm} {side} {out}',[r for r in X if r[0]['side']==side and r[0]['outcome']==out])
mk=[r for r in R if not r[0]['taker']]
print('maker BUY YES by price'); 
for lo,hi in ((0,.03),(.03,.08),(.08,.15),(.15,.25),(.25,.40),(.40,.70),(.70,1.01)): summ(f'  {lo}-{hi}',[r for r in mk if r[0]['side']=='BUY' and r[0]['outcome']=='Yes' and lo<=r[0]['price']<hi])
print('maker BUY NO by price')
for lo,hi in ((0,.40),(.40,.60),(.60,.75),(.75,.90),(.90,1.01)): summ(f'  {lo}-{hi}',[r for r in mk if r[0]['side']=='BUY' and r[0]['outcome']=='No' and lo<=r[0]['price']<hi])
print('by month, maker / taker')
for tk,nm in ((False,'maker'),(True,'taker')):
    bym=defaultdict(list)
    for r in R:
        if r[0]['taker']==tk: bym[time.strftime('%Y-%m',time.gmtime(int(r[0]['timestamp'])))].append(r)
    for m in sorted(bym): summ(f'  {nm} {m}',bym[m])
# lead time for maker buys
L=defaultdict(list)
for t,p,c,po in mk:
    d=evday(t)
    if d and t['side']=='BUY': L[min(4,int((calendar.timegm(d+(23,59,59))-int(t['timestamp']))//86400))].append((t,p,c,po))
print('maker buys by whole days before the end of the event day (UTC)')
for k in sorted(L): summ(f'  {k} day(s)'+('+' if k==4 else ''),L[k])
# daily P&L series by event day, drawdown, capital at risk
dy=defaultdict(float); cost=defaultdict(float)
for t,p,c,po in R:
    d=evday(t)
    if d: dy[d]+=p
    if d and t['side']=='BUY': cost[d]+=c
ds=sorted(dy); cum=peak=dd=0; 
for d in ds:
    cum+=dy[d]; peak=max(peak,cum); dd=max(dd,peak-cum)
v=[dy[d] for d in ds]; cs=sorted(cost.values())
print(f"event days {len(ds)}  total {cum:+.0f}  winning days {100*sum(x>0 for x in v)/len(v):.0f}%  mean/day {st.mean(v):+.0f} sd {st.pstdev(v):.0f}  worst {min(v):+.0f} best {max(v):+.0f}  max drawdown {dd:.0f}")
print(f"bought per event day: median ${cs[len(cs)//2]:.0f} p90 ${cs[int(.9*len(cs))]:.0f} max ${cs[-1]:.0f}")
big=sorted(R,key=lambda r:-r[1])[:8]; print('largest single-fill gains:',[(round(r[1]),r[0]['price'],r[0]['outcome'],r[0]['title'][38:80]) for r in big[:5]])
tot=sum(r[1] for r in R); srt=sorted((sum(p for t,p,c,po in R if t['condition_id']==c0),c0) for c0 in {r[0]['condition_id'] for r in big})
bm=defaultdict(float)
for t,p,c,po in R: bm[t['condition_id']]+=p
top=sorted(bm.values(),reverse=True); print('markets',len(bm),'top 10 markets share of pnl %.0f%%, top 100 %.0f%%'%(100*sum(top[:10])/tot,100*sum(top[:100])/tot),'| losing markets',sum(x<0 for x in top))
