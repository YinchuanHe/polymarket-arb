"""Trial 43: checks run after the score, none of them in the plan (research/clarifications/PLAN.txt).
Reads what trial43.py left in OUTDIR; no network.  trial43_checks.py OUTDIR
"""
import collections, gzip, json, math, statistics, sys, datetime as dt, re
OUT=sys.argv[1]
def ts(x):
    m = re.match(r"(.*\.\d{1,6})\d*Z$", x)
    return dt.datetime.fromisoformat((m.group(1) + "Z" if m else x).replace("Z", "+00:00")).timestamp()
rows=[r for r in json.load(open(f"{OUT}/rows.json")) if r["pre"] is not None and 0.05<=r["pre"]<=0.95]
sc={r["id"]:r for r in json.load(open(f"{OUT}/scored_rows.json"))}
mk={v["slug"]:v for v in json.load(open(f"{OUT}/markets.json")).values()}
feed={r["id"]:r for r in json.load(open(f"{OUT}/old_feed.json"))}
first=min(ts(r["createdAt"]) for r in feed.values())
old=[r for r in rows if r["t0"]<first-86400]
print("rows with tx time more than a day before the feed's first createdAt:",len(old), "labelled non-NONE:",sum(sc[r["id"]]["label"]!="NONE" for r in old))
for r in old[:5]: print("  ",dt.datetime.fromtimestamp(r["t0"],dt.timezone.utc).date(), feed[r["id"]]["createdAt"][:10], r["market"][:50], sc[r["id"]]["label"])
gap=[ts(feed[r["id"]]["createdAt"])-r["t0"] for r in rows]
print("createdAt minus txTimestamp, s: median",statistics.median(gap),"p5",sorted(gap)[len(gap)//20],"p95",sorted(gap)[-len(gap)//20], "over 1 day:",sum(abs(g)>86400 for g in gap))
def yes(f): return f[1] if f[4]==0 else 1-f[1]
def run(side_of, lo=30, hi=300, cap=200.0, sel=lambda r:True, drop=()):
    bets=[]
    for r in rows:
        if not sel(r) or r["market"] in drop: continue
        s=sc[r["id"]]; lab=side_of(s)
        if lab not in ("YES","NO"): continue
        m=mk[r["market"]]; t0=int(r["t0"])
        d=json.load(gzip.open(f"{OUT}/tape/{m['conditionId']}.json.gz","rt"))
        fs=m.get("feeSchedule") or {}; rate=float(fs.get("rate") or 0) if m.get("feesEnabled") else 0.0
        spent=shares=profit=0.0; value=s["value"]
        for f in sorted(d["fills"]):
            if not t0+lo<=f[0]<t0+hi: continue
            if (f[3]=="BUY")!=((f[4]==0)==(lab=="YES")): continue
            price=yes(f) if lab=="YES" else 1-yes(f)
            take=min(f[2],(cap-spent)/price) if price>0 else 0
            if take<=0: break
            worth=value if lab=="YES" else 1-value
            spent+=take*price; shares+=take; profit+=take*(worth-price-rate*price*(1-price))
        if shares: bets.append(dict(text=r["text"],t0=t0,shares=shares,spent=spent,profit=profit,market=r["market"],pre=r["pre"] if lab=="YES" else 1-r["pre"],how=s["how"],age=r["pre_age"]))
    return bets
def show(name,bets):
    by=collections.defaultdict(lambda:[0.0,0.0,9e18])
    for b in bets:
        t=by[b["text"]]; t[0]+=b["profit"]; t[1]+=b["shares"]; t[2]=min(t[2],b["t0"])
    per=sorted((t[2],t[0]/t[1]) for t in by.values()); x=[p for _,p in per]
    if len(x)<3: print(name,len(bets),"bets"); return
    mean=statistics.mean(x); se=statistics.stdev(x)/math.sqrt(len(x)); h=len(x)//2
    print(f"{name:>46}: {len(bets):4d} mkts {len(x):4d} texts | {100*mean:+6.2f}c (t {mean/se:+.2f}) | median {100*statistics.median(x):+.2f}c | up {sum(p>0 for p in x)}/{len(x)} | halves {100*statistics.mean(x[:h]):+.2f} {100*statistics.mean(x[h:]):+.2f} | ${sum(b['profit'] for b in bets):+.0f} on ${sum(b['spent'] for b in bets):.0f}")
lab=lambda s:s["label"]; opp=lambda s:{"YES":"NO","NO":"YES"}.get(s["label"])
R=run(lab); show("the rule",R)
show("the rule without the largest bet",run(lab,drop=("wch-can-nor-2026-05-31",)))
show("against the label (placebo)",run(opp))
show("NONE notes, takers who bought YES",run(lambda s:"YES" if s["label"]=="NONE" else None))
show("NONE notes, takers who bought NO",run(lambda s:"NO" if s["label"]=="NONE" else None))
show("the rule, $50 a market",run(lab,cap=50.0))
show("the rule, 60 to 300 s",run(lab,lo=60))
show("the rule, 120 to 300 s",run(lab,lo=120))
show("the rule, value from resolution only",[b for b in R if b["how"]=="resolved"])
show("the rule, value from the last fill",[b for b in R if b["how"]!="resolved"])
show("the rule, last price under 5 minutes old",[b for b in R if b["age"]<=300])
show("the rule, last price over 5 minutes old",[b for b in R if b["age"]>300])
ent=[b["spent"]/b["shares"]-b["pre"] for b in R]
print("entry price minus the price before the post, labelled side: mean %+.3f median %+.3f"%(statistics.mean(ent),statistics.median(ent)))
print("entry price: under 0.5:",sum(b["spent"]/b["shares"]<0.5 for b in R),"0.5-0.9:",sum(0.5<=b["spent"]/b["shares"]<0.9 for b in R),"0.9+:",sum(b["spent"]/b["shares"]>=0.9 for b in R))
for lo,hi in ((0,0.5),(0.5,0.9),(0.9,1.01)):
    show(f"the rule, entry price {lo} to {hi}",[b for b in R if lo<=b["spent"]/b["shares"]<hi])
ages=sorted(b["age"] for b in R); print("age of the last price before the post, s: median",ages[len(ages)//2],"p90",ages[int(.9*len(ages))])
by=collections.Counter(dt.datetime.fromtimestamp(b["t0"],dt.timezone.utc).strftime("%Y-%m") for b in R); print("bets by month",dict(sorted(by.items())))
print()
bf={r["id"] for r in rows if abs(ts(feed[r["id"]]["createdAt"])-r["t0"])>86400}
idm={r["market"]+str(int(r["t0"])):r["id"] for r in rows}
isbf=lambda b: idm[b["market"]+str(b["t0"])] in bf
show("the rule, notes loaded into the feed later",[b for b in R if isbf(b)])
show("the rule, notes posted through the feed",[b for b in R if not isbf(b)])
live=[b for b in R if not isbf(b)]
w=(max(b["t0"] for b in live)-min(b["t0"] for b in live))/604800
print("feed era: %d bets in %.0f weeks = %.1f a week; $%.0f a week at $200 a market; without the largest $%.0f a week"%(len(live),w,len(live)/w,sum(b["profit"] for b in live)/w,(sum(b["profit"] for b in live)-953)/w))
last=[b for b in R if b["t0"]>=dt.datetime(2026,7,1,tzinfo=dt.timezone.utc).timestamp()]
for b in last: print("   %s %-55s entry %.3f profit a share %+.3f  $%+.0f on $%.0f"%(dt.datetime.fromtimestamp(b["t0"],dt.timezone.utc).date(),b["market"][:55],b["spent"]/b["shares"],b["profit"]/b["shares"],b["profit"],b["spent"]))
losers=sorted(R,key=lambda b:b["profit"])[:6]
for b in losers: print("   loss %s %-55s entry %.3f $%+.0f on $%.0f"%(dt.datetime.fromtimestamp(b["t0"],dt.timezone.utc).date(),b["market"][:55],b["spent"]/b["shares"],b["profit"],b["spent"]))

print()
def run2(maxp, cap=200.0, lo=30, hi=300):
    bets=[]
    for r in rows:
        s=sc[r["id"]]; lab=s["label"]
        if lab=="NONE": continue
        m=mk[r["market"]]; t0=int(r["t0"])
        d=json.load(gzip.open(f"{OUT}/tape/{m['conditionId']}.json.gz","rt"))
        fs=m.get("feeSchedule") or {}; rate=float(fs.get("rate") or 0) if m.get("feesEnabled") else 0.0
        spent=shares=profit=0.0; value=s["value"]
        for f in sorted(d["fills"]):
            if not t0+lo<=f[0]<t0+hi: continue
            if (f[3]=="BUY")!=((f[4]==0)==(lab=="YES")): continue
            price=yes(f) if lab=="YES" else 1-yes(f)
            if price>maxp: continue
            take=min(f[2],(cap-spent)/price) if price>0 else 0
            if take<=0: break
            worth=value if lab=="YES" else 1-value
            spent+=take*price; shares+=take; profit+=take*(worth-price-rate*price*(1-price))
        if shares: bets.append(dict(text=r["text"],t0=t0,shares=shares,spent=spent,profit=profit,market=r["market"]))
    return bets
for mp in (0.999,0.98,0.95,0.90):
    for cap in (200.0,100.0):
        show(f"fills at {mp} or less, ${cap:.0f} a market",run2(mp,cap))
