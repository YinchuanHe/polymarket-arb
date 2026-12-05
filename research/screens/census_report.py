"""Families of open markets: size, spread, fee. Usage: census_report.py OUTDIR"""
import json,sys,re,statistics as st
from collections import Counter,defaultdict
D=json.load(open(sys.argv[1]+'/census.json')); E=D['events']
def has(e,*tags): return any(t in e['tags'] for t in tags)
T=lambda e:(e['title'] or '').lower()
FAM={
 '1 shares and indices vs options': lambda e: has(e,'stocks','equities','indices','earnings','stock-prices','sp500','nasdaq') or re.search(r'\b(nvda|tsla|aapl|msft|amzn|meta|googl|s&p|nasdaq|dow jones|spy|qqq)\b',T(e)) and re.search(r'close|above|hit|finish|price',T(e)),
 '2 rate decisions vs futures': lambda e: has(e,'fed-rates','fomc','Global-Rates','ecb','boe','boj') ,
 '3 sports vs bookmaker': lambda e: has(e,'sports','games') and not has(e,'esports'),
 '3b esports': lambda e: has(e,'esports'),
 '4 gold, oil, currencies vs options': lambda e: has(e,'gold','oil','commodities','forex','silver','crude-oil','currencies') or re.search(r'\b(gold|silver|crude|wti|brent|eur/usd|usd/jpy)\b',T(e)),
 '5 crypto targets, coins other than BTC and ETH': lambda e: has(e,'crypto-prices','hit-price') and not re.search(r'bitcoin|ethereum|\bbtc\b|\beth\b',T(e)) and not re.search(r'up or down',T(e)),
 '5b crypto targets, BTC and ETH (what opt1 trades)': lambda e: has(e,'crypto-prices','hit-price') and re.search(r'bitcoin|ethereum',T(e)) and not re.search(r'up or down',T(e)),
 '6 crypto up or down, hourly and longer': lambda e: re.search(r'up or down',T(e)) and not re.search(r'\b5m\b|5 min|5-min|15m|15 min',T(e)+' '+(e['slug'] or '')),
 '6b crypto up or down, 5 and 15 minute': lambda e: re.search(r'up or down',T(e)) and re.search(r'\b5m\b|5 min|5-min|15m|15 min',T(e)+' '+(e['slug'] or '')),
 '13 counting markets (posts, and the like)': lambda e: has(e,'tweets-markets','elon-tweets','tweet-markets') or re.search(r'# of|number of (tweets|posts)|how many (tweets|posts|times)|tweets from|posts from',T(e)),
 '14 economic prints vs nowcasts': lambda e: has(e,'inflation','cpi','jobs-report','gdp','unemployment','economic-data','jobs') or re.search(r'\b(cpi|inflation|unemployment rate|nonfarm|payrolls|gdp)\b',T(e)),
 '15 will X be said': lambda e: has(e,'mentions','mention-markets') or re.search(r'\bsay\b|\bmention',T(e)),
 'weather (trial 19)': lambda e: has(e,'weather'),
}
tot=sum(e['v24'] for e in E)
print(f"{'family':52s} events markets  24h vol  share  two-sided  med spread  med depth$  fee rates            rewards/day")
for name,f in FAM.items():
    X=[e for e in E if f(e)]
    ms=[m for e in X for m in e['markets']]
    two=[m for m in ms if m['bid'] and m['ask'] and 0.05<=(m['bid']+m['ask'])/2<=0.95]
    sp=sorted(m['ask']-m['bid'] for m in two); lq=sorted(m['liq'] for m in two)
    fees=Counter(m['fee'] for m in ms).most_common(3)
    v=sum(e['v24'] for e in X)
    print(f"{name:52s} {len(X):6d} {len(ms):7d} {v/1e3:7.0f}k {100*v/tot:5.1f}%  {len(two):8d}  {sp[len(sp)//2] if sp else 0:10.3f}  {lq[len(lq)//2] if lq else 0:10.0f}  {str(fees):22s} {sum(m['rew'] for m in ms):.0f}")
    print('      e.g.',[ (e['title'] or '')[:46] for e in sorted(X,key=lambda e:-e['v24'])[:4]])
import datetime
S=[s for s in D['series'] if (s['created'] or '')>='2026-10-06']
print('\nseries created since 2026-10-06:',len(S),'| with 24h volume over $10k:',sum(1 for s in S if s['v24']>1e4))
for s in sorted(S,key=lambda s:-s['v24'])[:25]: print(f"   {s['created'][:10]}  24h ${s['v24']:9.0f}  {s['rec'] or '':8s} {s['slug'][:60]}")
