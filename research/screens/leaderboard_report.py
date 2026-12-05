"""Where accounts with real trading profit and small fills cluster. Usage: leaderboard_report.py OUTDIR"""
import json,sys,statistics as st
D=json.load(open(sys.argv[1]+'/leaderboard.json')); B,S=D['board'],D['stats']
got=sum(1 for v in S.values() if v.get('trade_pnl') is not None); print('accounts',len(S),'with totals',got)
print("Lifetime totals of the accounts in each category's top 400 for the month. 'small steady' = trading profit above $2,000 before rewards,")
print("at least 2,000 fills, average fill under $50, profit at least 2% of dollars traded.")
print(f"{'category':10s} {'ranked':>6s} {'profit>0':>8s} {'steady':>7s} {'their profit':>13s} {'median %':>9s} {'median fill':>11s}  {'rewards share':>13s}")
keep={}
for c,rows in B.items():
    X=[S[r['user_id']] for r in rows if S.get(r['user_id'],{}).get('trade_pnl') is not None and (S[r['user_id']].get('volume_usdc') or 0)>0 and (S[r['user_id']].get('trade_count') or 0)>0]
    pos=[x for x in X if x['trade_pnl']>0]
    ok=[x for x in X if x['trade_pnl']>2000 and x['trade_count']>=2000 and x['volume_usdc']/x['trade_count']<50 and x['trade_pnl']/x['volume_usdc']>=0.02]
    keep[c]=ok
    med=lambda v: st.median(v) if v else 0
    rew=sum((x.get('wallet_income') or 0) for x in ok); tp=sum(x['trade_pnl'] for x in ok)
    print(f"{c:10s} {len(X):6d} {len(pos):8d} {len(ok):7d} {tp:13.0f} {100*med([x['trade_pnl']/x['volume_usdc'] for x in ok]):8.1f}% {med([x['volume_usdc']/x['trade_count'] for x in ok]):11.1f}  {100*rew/(tp+rew) if tp+rew else 0:12.0f}%")
print('\nmonth-board profit (the board\'s own figure) of the ranked accounts, by rank: ')
for c,rows in B.items():
    p=[r['pnl'] for r in rows]; print(f"  {c:10s} #1 {p[0]:10.0f}  #50 {p[49]:9.0f}  #200 {p[199]:8.0f}  #400 {p[-1]:8.0f}   volume of #50-#400 median {st.median(r['volume'] for r in rows[49:]):9.0f}")
