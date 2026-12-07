# Trial log

Everything that has been tested, including what failed. The more things are tried, the more likely one of them looks good by chance, so a new result is judged against this whole list and not on its own.

**Tally at 2026-12-01: 16 directions, roughly 110 variants or result cells. None clears the bar in `research/README.md`.**

**Tally at 2026-12-07: 23 directions. Trials 17 to 23 added about 90 cells and eight single-rule tests. None clears the bar. One strategy, trial 15, is in paper.**

| # | Direction | Variants tried | Result | Status |
|---|---|---|---|---|
| 1 | Structural arbitrage in multi-outcome events (buy all YES, buy NO sets) | 2 set types over 16,134 events | $0.72 after fees in total | Dropped |
| 2 | Maker markout on public trades (small fills, front of queue assumed) | 2 reference prices × category, tier, spread, size | +0.35% to +0.5% of flow | Superseded by 10: the front-of-queue assumption does not hold |
| 3 | Spread market making, paper | join; step inside; touch-fill and move-past-fill rules | −$67.76 in 25 hours on $5,559 filled (−1.22%), estimated rewards $7.83 | Stopped 2026-12-02 |
| 4 | Reward farm, paper | 1 depth (60% of range), minimum size | farm1, 24 hours: fills −$29.93 on $2,790 (−1.07%), estimated rewards $161. Weather markets alone: −$35 on fills for $10 of rewards. It ended with $1,036 of positions in markets it had left, more than its capital, and one market's estimate was twice its pool | Open as farm2: no weather, 3 days from resolution, $900 capital limit, works off positions. farm2 after 24 hours: fills −$176.45 on $3,796 (−4.6%), estimated rewards $204, so fills cost 86% of the estimate against a gate of 50%. Two more estimates above the pool now listed. It hit its $200 stop-loss after 28.7 hours (−$201.81, 87%) and halted. At the gate, 72 hours: −$112.78 against $232.56, 48.5%, so it passes, on the price of leftover positions and within a range of 46.5% to 53.5% over the last three hours; without markets under $1 and with two estimates capped at their pool it is 59%. Next: real-money calibration, switched on by the owner |
| 5 | Buying near-certain outcomes | logged-price first entry (biased by volume selection); per-event share weighting (biased); first executed trade per market (kept) × 7 price buckets × 2 roles | No edge at 0.95 and above, all within error | Dropped |
| 6 | Copying profitable wallets | 3 wallet groups × 4 delays × 3 horizons | Past winners do not persist; follower −5.6% (se 3.5) | Dropped |
| 7 | Weather markets against a public forecast | 2 decision times × 2 models × 4 thresholds | Market far sharper; −32% to −52% per dollar | Dropped |
| 8 | Threshold ladders (ordering violations) | 607 ladders | 1 real violation, 0.76% for up to 13 months of lock-up | Dropped |
| 9 | Liquidity reward survey | 2 quote placements × 2 category sets | Median 0.45% of capital a day, estimated | Input to 4 |
| 10 | Replay on historical books, single markets | 8 quoting rules × 6 blocks | All negative: spread rule −0.92% of dollars filled at 60 min (se 0.28) | Decided against 3 |
| 11 | Replay on historical books, complete-set market making | 4 variants × 6 blocks | All negative at midpoint, close-out and resolution | Dropped |
| 12 | Split + convert, keep the long shots | 2 cut-offs × 2 universes | Kept basket costs about its own ask; no arbitrage | Dropped |
| 13 | Crypto target prices against option-implied value | logged prices (artefact: +38%); executed prices × 3 families × 4 thresholds × time-left, price and half-period splits (about 40 cells) | +9% per dollar, se 13, t about 0.7; one cell of seven at t 2.3 | Lead only. Not evidence |
| 14 | Trade pattern of the top crypto account | 1 account, chosen because it ranks first | 81% of its dollars bought below model value; +8.4% if held; +$2.8M over 15 months | Description of one survivor |
| 15 | Option-implied value, paper (`pmarb/taker.py`) | 1 rule: 5c threshold, strike-by-strike Deribit volatility, exit at fair value | 39 hours: +$30.35 on $443 traded; +$36.87 on 10 closed or settled markets, −$6.52 on 7 open ones, both after fees. One settled market made +$33.93. At 87.5 hours: +$971.64 on $2,349 traded; +$963.55 on 33 closed or settled markets (22 up, 11 down), +$8.09 on 17 open ones. Five markets, all bets on Bitcoin falling, made 95% of it during one fall to about $53,500 | Open until 2026-12-09: 33 of the 60 positions the gate needs, and one correlated outcome so far |
| 16 | Deadline ladders ("by March 31" against "by June 30") | 436 ladders, 1,981 pairs | $1.54 after fees in total. A first run showed $9,321: deadlines written without a year were dated a year late | Dropped |
| 17 | Obscure event markets (small, unnoticed, not weather or price markets) | final-volume tiers (biased: +12c to +16c, discarded); ex-ante tiers (open 7+ days, under $500 / $500-5k / over $5k traded so far) × 2 sides × 6 price buckets × with and without elections, about 75 cells; 1 pooled cut | Outside elections nothing reaches t 2: takers buying NO +1.9c a share after fees (se 2.4), buying YES −1.4c (se 2.6). The one strong cell, NO at 0.50-0.70, is midterm markets: one correlated outcome. Median trade $10 | Dropped |
| 18 | Trade pattern of an account promoted for 5-minute Bitcoin markets (a post credited it with $1.47M and a "Kalman drift + Kelly" system) | 1 account, chosen because a post advertised it; lifetime figures and its last 20,000 trades (38 hours, 506 markets) | The $1.47M is profit before fees. Fees paid $1.65M, so trading lost $150k; fee rebates and rewards of $693k make the net +$543k on $174M traded (0.3%). It buys both Up and Down in 91% of markets, 42% of its dollars at 0.95 or above; gross +0.8% of dollars (t 1.2), below the taker fee | Description of one account. Not the system the post describes, and not reachable with $1,000 |
| 19 | Temperature bins one day ahead, with no forecast; and the trade pattern of an account promoted for weather markets | Account: 1, chosen because a post advertised it (one of four with the same name), all 195,331 fills. Bins: 6 price cells and 1 pooled cut at 1 decision time, 11,330 bins in 1,030 events on 21 dates; 1 selection test. Plan in `research/weather_bins/PLAN.txt`, written first | The account's trading made +$56,697 on $1.11M (+5.1%, t 4.6 by day, 255 days), 86% of it through resting orders. Buying NO carries it (+5.1%, t 5.2); buying YES is +6.7% (t 2.0), half of it from orders under 3c. Fills the day before the event make +8.4%, fills at listing +0.8%. The bins themselves are priced right at the midpoint: NO on every bin at 0.10-0.60 makes +0.1c a share (t 0.2), and no price cell reaches t 2. The bins the account bought NO in make +2.4c at the midpoint (t 1.9); the ones it left make −0.6c | Dropped as a rule without a forecast. The account's edge is which bins it picks and the spread it is paid for resting, and neither can be copied from outside |
| 20 | Bundle ("Combo") contracts bought below the product of their leg prices (a post credited a bot with $424k from it; the account it linked has no bundle profit) | 1 rule fixed first (fee-inclusive price 2c or more under the product), on 2 samples: 3,000 positions with buyers and quoters mixed, then 12,000 buyers' positions after separating the quoters. 154,991 resolved positions of 580 leaderboard accounts, 2026-06-11 to 2026-12-05. Plan in `research/bundles/PLAN.txt`, written first | Buyers pay a median 1.5c over the product with the fee. 550 accounts lost $1.14M on $13.6M (−8.4%); 158 are ahead. The rule: 158 of 11,814 buys qualify (1.3%), −1.2c a share (t −0.3), halves +11c and −13c. Those bundles won 31% against a product of 39%, so the leg prices were the stale side. The mixed first sample showed +6.6c (t 2.3), half of it one quoter's buy-backs. Quoters: +0.1% on $12.6M selling, +22.5% on $0.46M buying back (t 1.6) | Dropped. Every bundle is sold by a market maker quoting in 400 ms; quoting needs sports prices for 40,000 legs and collateral far past $1,000 |
| 21 | The options rule (trial 13) on Solana and XRP targets | 1 rule fixed first: buy the taker's side when model value − price − fee is 5c or more, hold to resolution. 5,136 closed markets June to November, 34,653 usable taker trades worth $4.5M. Volatility: ETH's Deribit index scaled by the coin's realised volatility against ETH's. Plan in `research/crypto_targets/ALTS_PLAN.txt`, written first | 1,265 signals in 597 markets over 27 weeks: +1.8% per dollar (t 0.23), halves −2.9% and +6.3%. Solana −1.1%, XRP −0.7% by weekly means | Failed. The volatility is a proxy, so the rule is not shown on these coins; it is not shown to be wrong either |
| 22 | Funding carry: short a share or index perpetual, hold the share, collect the hourly funding | 1 rule fixed first: each weekday, hold when the last week's funding averaged over 10% a year. 45 perpetuals, hours before 2026-10-20 only (the screen had read the later ones). 0.12% charged per open or close, premium changes included. Plan in `research/perp_carry/PLAN.txt`, written first | Funding alone +20.7% a year on what the rule held; after premium changes and costs +10.8% a year (t 1.4 on 19 weeks), halves +17.0% and +1.7%. Always short everything: +7.1% (t 2.4). Later hours, already seen: +8.9% | Failed its mark of 15% a year, t 3, both halves. The payment is real and small: about 5% a year on the capital of both legs |
| 23 | Betting 15-minute Bitcoin "Up or Down" markets on the direction a model of 31 technical features predicts (a video mines such formulas with genetic programming and scores them on Binance bars at a fixed price of 0.50) | 3 rules fixed first: boosted trees on the 31 features with 3% tails (primary) and 10% tails, and one range-position feature bet against. Fitted on the two years of bars before the markets. 11,511 markets, 2026-08-09 to 2026-12-07, bought at the first taker price of that side in seconds 2 to 30 with each market's fee. The screen used bars before 2025 and the costs of 547 markets. Plan in `research/gp15/PLAN.txt`, written first | The features do predict the Binance bar: 60.8% of 6,298 bets in 2023-2024, and 57.6% of these 646. But the market settles on a 60-second Chainlink average, where the same bets win 53.9%, and the model's side costs 0.521 against 0.482 for the other, so 53.3% must win. +1.5c a share (t 0.7 by day), halves +0.4c and +2.7c. 10% tails −0.2c on 2,130 bets; the single feature +0.6c | Failed. The video's backtest uses the wrong outcome and the wrong price; with the real ones nothing is left. The genetic search was not run: the trees are the stronger predictor on the same inputs |

Note, 2026-12-05: the trade feed used for trials 14 and 18 returns only the fills an account took, unless asked otherwise. The lifetime figures in those rows come from the account totals and stand. The trade patterns in them describe taker fills only.

Correction, 2026-12-03: until this date the paper service's P&L left out any market that had been closed out and was no longer quoted. Rebuilt from the fills, the 24-hour figures for trials 3 and 4 (farm1) do not change by more than $0.10. farm2 and the options run were affected, and the figures above are the rebuilt ones.

## Decision gates

These are historical research criteria. See the [pipeline handoff](../docs/PIPELINE.md#options-trial-and-promotion-decisions) for the later version-bound options trial and its authorized live tier.

Set on 2026-12-02, before the results were in, so they cannot be moved to fit them. Paper testing ends on 2026-12-09 whatever the outcome.

| Date (UTC) | Strategy | Passes when | If it passes | If it fails |
|---|---|---|---|---|
| 2026-12-05 02:40 | Reward farm, paper (`farm2`, 72 hours) | What the fills lost is no more than half of the estimated rewards | Real-money calibration with `pmarb/live.py`: $150 budget, $30 stop-loss, 3 days | Dropped |
| 2026-12-09 02:40 | Reward farm, calibration | Rewards actually paid are at least half of the estimate, and exceed what the real fills lost | Raise the budget in steps, up to the full $1,000 | Dropped |
| 2026-12-09 02:40 | Option-implied value, paper (`opt1`, 8 days) | At least 60 closed or settled positions; P&L on them above +5% of dollars traded after fees; positive in each half of the period | Real money at the paper size: $20 a trade, $300 in total, for one week | Dropped |

Result, 2026-12-05: the paper farm passes its gate at 48.5%, narrowly (see trial 4 and `reports/2026-12-05/farm-gate.txt`). The calibration uses the same market rules as the run that was tested: no weather, three days from resolution.

If nothing passes, no real money goes in. Real orders are switched on by the owner, on the owner's server, and by nobody else.

## Reserved data

These blocks of the PMXT order book archive have not been downloaded or looked at. They are for one final check of a strategy that is about to receive real money, and each may be opened once.

| Block (UTC start, 7 hours) | Opened |
|---|---|
| 2026-06-10T08 | no |
| 2026-06-24T16 | no |
| 2026-07-13T04 | no |
| 2026-08-01T10 | no |

Only the hour 2026-08-01T12 has been confirmed to exist (size check, not read).
