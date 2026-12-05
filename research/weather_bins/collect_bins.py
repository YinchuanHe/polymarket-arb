"""Day-ahead price and result of every temperature bin on 21 dates (see PLAN.txt). Usage: collect_bins.py WORKDIR"""
import json,sys,re,time,calendar,requests
from concurrent.futures import ThreadPoolExecutor
from datetime import date,timedelta
S=sys.argv[1]
import os; os.makedirs(S+'/trial19',exist_ok=True)
A=json.load(open(S+'/weather_acct/all_tagged.json'))
pre=sorted({re.sub(r'-on-[a-z]+-\d+-\d{4}$','',t['event_slug']) for t in A if 'temperature' in t['title'].lower()})
MN='january february march april may june july august september october november december'.split()
dates=[date(2026,10,1)+timedelta(days=3*i) for i in range(21)]
import threading; loc=threading.local()
def sess():
    if not hasattr(loc,'s'): loc.s=requests.Session(); loc.s.headers["User-Agent"]="pmarb-scanner/0.1"
    return loc.s
def get(url,params):
    for a in range(5):
        try:
            r=sess().get(url,params=params,timeout=40)
            if r.status_code==200: return r.json()
        except Exception: pass
        time.sleep(1+2*a)
    return None
def event(args):
    p,d=args; slug=f"{p}-on-{MN[d.month-1]}-{d.day}-{d.year}"
    e=get("https://gamma-api.polymarket.com/events",{"slug":slug})
    if not e: return []
    T=calendar.timegm((d-timedelta(days=1)).timetuple())+12*3600
    out=[]
    for m in e[0].get('markets') or []:
        try: toks=json.loads(m['clobTokenIds']); pr=[float(x) for x in json.loads(m['outcomePrices'])]
        except Exception: continue
        if not m.get('closed') or sorted(pr)!=[0.0,1.0]: continue
        out.append({"event":slug,"date":d.isoformat(),"cid":m['conditionId'],"slug":m['slug'],"yes":toks[0],"won":pr[0],"T":T,"vol":m.get('volumeNum'),"start":m.get('startDate')})
    return out
def price(m):
    h=get("https://clob.polymarket.com/prices-history",{"market":m['yes'],"startTs":m['T']-6*3600,"endTs":m['T']+60,"fidelity":60})
    pts=[x for x in (h or {}).get('history',[]) if x['t']<=m['T']+60]
    m['p']=pts[-1]['p'] if pts else None; m['pt']=pts[-1]['t'] if pts else None
    return m
with ThreadPoolExecutor(10) as ex:
    ms=[m for r in ex.map(event,[(p,d) for p in pre for d in dates]) for m in r]
    print('events',len({m['event'] for m in ms}),'bins',len(ms),flush=True)
    ms=list(ex.map(price,ms))
json.dump(ms,open(S+'/trial19/bins.json','w')); print('priced',sum(m['p'] is not None for m in ms),'of',len(ms))
