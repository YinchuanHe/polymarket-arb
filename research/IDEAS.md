# Discovery funnel

Ideas enter wide and leave narrow. Many are looked at side by side and cheaply; a few earn a backtest; fewer earn a paper run; what survives that trades real money. Nothing waits in line behind anything else.

## Stages

| Stage | At once | Cost of one idea | It goes on when | Record |
|---|---|---|---|---|
| 0. Pool | No limit | A line | Someone can say how it would be screened | The pool below |
| 1. Screen | Eight or more a round, side by side | An hour or less, public data | Three answers are yes: is the money real, is it there at $1,000, is it clear who loses to us and why they would keep losing | One line a screen in the pool, kept when it fails too |
| 2. Backtest | Two or three | A day; plan written before the data | The [rules](README.md#rules-for-calling-something-a-result): tradable prices, costs in, t 3 or more, same sign in both halves | A row in the [trial log](TRIALS.md) |
| 3. Paper | One or two | A version-pinned window on the paper service | `pmarb.promotion` on the full window | The trial manifest and the portal |
| 4. Real money | One tier at a time | The tier's loss limit | The operator approves the next tier | The live journal |

Stages 0 to 2, and the code that carries a survivor into stage 3, need nobody's go-ahead. Deploying a paper run and every real-money tier are the operator's.

## What a wide mouth costs

Screening many ideas means some will look good by luck. Two things keep that out of the money:

- A screen is not a result. It may use any data and any cut, and it decides only whether a backtest is worth a day.
- The backtest uses data the screen did not touch, with its plan written first. Every screen is counted here and every backtest in the trial log, so the number of tries is always known.

## Sources

- Posts the owner sends.
- The leaderboard (`data-api.polymarket.com/v2/leaderboard`) and account totals (`/v2/user-stats`): accounts whose trading pays before rewards and rebates, at position sizes near ours. Such an account is a survivor. It supplies a hypothesis, never evidence.
- Markets with a liquid outside price for the same event. The one strategy still alive, option-implied value on crypto targets, is of this kind.
- Changes on the exchange: new market series, fee and reward schedules, the matching-engine migration of 2026-12-14.

## Pool

The portal's Discovery page shows the four tables below (pool, in backtest, in paper, dropped), read from this file on `trading-pipeline` every five minutes. It finds them by their headings and takes the pool's state from the word before the colon in Status, so keep both.

Status is one of: unscreened, screening, to backtest, dropped (with the reason), waiting (with what for). Round 1 was screened on 2026-12-05 (`reports/2026-12-05/screen-round-1.txt`), round 2 on 2026-12-07 (`reports/2026-12-07/screen-round-2.txt`). Idea 30 came from a video on 2026-12-07 and went straight through (`reports/2026-12-07/gp15.txt`). Idea 33 came from a post on 2026-12-08 and was dropped at its screen (`reports/2026-12-08/updown-maker.txt`). Scripts are in `screens/`.

| # | Idea | Screen | Status |
|---|---|---|---|
| 1 | Share-price and index "close above" markets against listed options | 1,253 markets on 47 tickers, $80k a day, median spread 11c, fee rate 0.05. `screens/shares_snapshot.py` reads them with Schwab option chains | waiting: the operator's snapshot in US market hours |
| 10 | Monthly average GPU rental price | Four series, $320k to $730k a day, 1c spreads. No month has resolved, so there is nothing to backtest. A naive model and the market are up to 60c apart for December; the snapshot is saved | waiting: December resolves 2027-01-01 |
| 11 | Quoting only in thin hours | Maker markout by hour of day from the trial 2 data | unscreened |
| 12 | Reward pools on their first days, before other makers arrive | Our reward share on day one against day seven, from the reward survey | unscreened |
| 16 | Maker markout after the 2026-12-14 engine migration | The trial 2 method on two weeks of new tape | waiting: 2026-12-14 |
| 17 | Temperature bins with a forecast of our own | The board's weather category holds the most small steady winners: 74 of 399, median fill $10. Trial 7 found the market far sharper than a public forecast, so this needs a better forecast than the public ones | waiting: a forecast source that beats trial 7's |
| 23 | Quoting buy-backs of bundles from holders who sell early | Trial 20: quoters made +22.5% on $0.46M buying back (t 1.6). Kalshi now gives a free price for main-league legs. Needs a quoting connection that answers in 400 ms | waiting: the operator's call on building a quoter |
| 24 | Daily index and share "up or down" markets valued from the perpetuals' public index feed | Small steady winners in finance trade them. The perpetual API gives a live index for SP500, NAS100 and 40 shares at no cost | unscreened |
| 26 | GPU rental markets against the GPU perpetuals on the same index | The B200 perpetual pays longs 249% a year, so it trades far below its index; the monthly market prices a fall too. Are the two consistent | unscreened |
| 27 | Weekly AI-lab market-share markets against the public ranking | Small steady winners in tech trade them; the ranking is public every day | unscreened |
| 28 | Taker reward pools on newly listed pre-IPO perpetuals | $3,000 a day for seven days on the last listing. Worth it only if the pool is large against the volume | unscreened: measure on the next listing |
| 32 | Kronos, an open model pre-trained on candlesticks, to call the next 5- and 15-minute Bitcoin bar (a post, 2026-12-08, quoting a win rate above 90%) | The 90% is not a win rate: the paper (arXiv 2508.02739) reports a rank correlation with returns 93% higher than the next model's, and such correlations are a few hundredths. It reads the same candles as trials 23 to 26, which reached 54% right against a price of 0.52. The model and weights are public, so it can be run on the markets of trial 26 as it is | waiting: the run was stopped by this session's permission check (downloading and running the public weights); the owner's go-ahead or a run on the owner's machine |

## In backtest

| # | Idea | What the screen found | Plan |
|---|---|---|---|
| 25 | Resting orders several cents from the midpoint, filled only by sweeps | After a one-minute move of 5c or more the midpoint gives back 2.0c in 30 minutes and 3.2c in two hours (t −3.7, −4.4; 260 moves in 69 busy markets). A midpoint is not a price, so it may be the book refilling | Replay on the archived order books with `research/replay`: one distance, one exit rule, written first |
| 31 | Buying during the window of 5-minute Bitcoin markets when a model on per-second Binance prices disagrees with the price (the owner, 2026-12-08) | Trial 27 passed its written bar: +1.27c a share on 23,540 bets, t 3.8, both halves. The gain is one second of timing: +0.25c with data a second older, a loss from three seconds. `reports/2026-12-08/mid-window.txt` | Live shadow run, no orders: the real ask when our signal is ready and one and two seconds later, against the price the test assumed. Within half a cent: paper trial. A cent or more worse: dropped |

## In paper

| Strategy | Run | Since | Note |
|---|---|---|---|
| Option-implied value on crypto targets (trial 15) | `paper-trader / opt1` | 2026-12-01 | Decision 2026-12-09 |
| The options rule sized by a loss budget, without and with a 20% stop (trial 28) | `paper-trials / risk1`, `stop1` | Not started: the operator adds the records | Criteria in `opt_stops/PAPER.txt`. The backtest found no stop that beats `opt1`'s exit |

## Dropped at the screen or parked

Temperature bins moved back to the pool as idea 17 after the leaderboard sweep.

| Idea | Why |
|---|---|
| Copying a profitable maker | Its fills come from resting first in the queue; a copy rests behind it |
| 2. Rate decisions against futures | $11.8M a day, but it is the most watched market on the site and the futures are public. Nobody obvious to lose to us |
| 4. Gold, oil and currency targets | A handful of real markets, under $300k a day together |
| 6. Hourly and daily crypto "up or down" | 11 markets, $113k a day, 3c spread: too little to trade around |
| 7. Consistency between "reach X by" and "close above X on" | 87 pairs on live books, none costs less than 1 after fees; the cheapest is 1.003 |
| 8. Leaderboard sweep | Done as a source, not a strategy: 3,459 accounts across 11 categories. It produced idea 17 |
| 14. Economic-print bins against nowcasts | $73k a day and a few prints a month: too few independent bets to learn from |
| 15. "Will X be said" markets | The 50th account on the month's board made $179 |
| 3. Sports against a sharp line | Kalshi's public prices serve as the line. 842 main-league games: the two venues are within 1c in 90% of games before the start, 2c or more apart in 1.5% |
| 5. The options rule on more coins | Trial 21: Solana and XRP, 1,265 signals in 27 weeks, +1.8% per dollar (t 0.23), halves of opposite sign. Volatility was a proxy |
| 9. Scheduled data releases | Screened as moves of any cause: became idea 25 |
| 13. Counting markets against a pace model | 22 closed events: no price cell is off by more than its noise a day ahead. Nothing without a pace model |
| 19. Holding yield on tagged markets | 4% a year on $1,000 is $40 |
| 20. Taker and maker fee rebates | Both start at $200,000 of weighted volume in 30 days |
| 21. Buying the winner after the deciding minute | 2,068 daily crypto markets: decided within a minute; 54 close ones in six weeks |
| 22. Funding carry on share perpetuals, hedged with the shares | Trial 22: +10.8% a year while held (t 1.4), second half +1.7%. About 5% a year on the capital. Perpetual liquidity rewards need 1% of a tier's maker volume |
| 18. Bundles bought below the product of their legs (from a post, 2026-12-05) | Bundles have no book: a market maker quotes each one in 400 ms. 550 leaderboard accounts lost $1.14M on $13.6M of them. 1.3% of buys were 2c under the product, and those lost 1.2c a share (t −0.3). The quoters' side made +0.1% on $12.6M. Trial 20, `reports/2026-12-05/bundles.txt` |
| 30. Formulas of technical features on 15-minute Bitcoin markets (from a video, 2026-12-07) | The features do call the next Binance bar: 55 to 58% of bets. Polymarket settles on a 60-second Chainlink average, where the same bets win 53 to 54%, and sells the predicted side at 0.52. Trial 23 (boosted trees): +1.5c a share, t 0.7. Trial 24 (the genetic search itself, 940,000 formulas): +1.0c, t 0.7, and +0.15c at the fee charged since 2026-11-20. About $60 a month at the size the opening seconds hold. Trial 25: 5-minute Bitcoin is priced exactly (−0.05c on 1,909 bets); 15-minute Ether +1.6c (t 0.8) with $67 traded in the entry seconds. `reports/2026-12-07/gp15.txt`, `gp15-search.txt`, `gp15-wider.txt` |
| 29. The first seconds of 5- and 15-minute Bitcoin markets, valued from per-second prices | Trial 26: the markets settle on the mean of the 60 seconds before each end, and the price before the start already calls the outcome as well as a model on per-second data (0.614 against 0.616). Bets where the two disagree by 3c: +0.4c a share (t 0.6), −0.5c at today's fee. `reports/2026-12-07/first-seconds.txt` |
| 33. Resting bids on both sides of 5-minute Bitcoin markets, a few cents under a Black-Scholes value from Binance (from a post, 2026-12-08, with an open-sourced bot) | The bot's own paper test loses: −$2.06 a market at its defaults (t −6.9), +$0.28 at its best setting (t 1.19), and its earlier live version lost 1 to 2c a share to takers who arrive before the cancel. The account shown as proof has paid $198k in taker fees and half its lifetime profit is rebates. Trial 30, its last 7.6 days: rested fills +0.30c a share (t 0.7), second half −0.04c; taken fills +0.81c (t 1.7); an Up and a Down together cost it 1.0115. $13.8M a day trades there, so the money is real, but a resting order keeps what the fastest canceller leaves, and the bot reacts in 50 ms. `reports/2026-12-08/updown-maker.txt` |
