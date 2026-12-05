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

Status is one of: unscreened, screening, to backtest, dropped (with the reason), waiting (with what for). Round 1 was screened on 2026-12-05; its numbers are in `reports/2026-12-05/screen-round-1.txt` and its scripts in `screens/`.

| # | Idea | Screen | Status |
|---|---|---|---|
| 1 | Share-price and index "close above" markets against listed options | 286 markets, $128k a day, median spread 24c, fee rate 0.05, about $235 resting. Wide enough for a model to matter; needs a free option-chain source confirmed | screening |
| 3 | Sports markets against a sharp bookmaker's line | 27,663 markets, $6.7M a day, median spread 7c, fee rate 0.05. Sixteen small steady winners on the board. No free history of a sharp line found | waiting: a line source |
| 9 | Scheduled data releases: does the market lag the futures in the minutes after | Price path of ten past releases | unscreened |
| 11 | Quoting only in thin hours | Maker markout by hour of day from the trial 2 data | unscreened |
| 12 | Reward pools on their first days, before other makers arrive | Our reward share on day one against day seven, from the reward survey | unscreened |
| 13 | Counting markets (posts in a week, and the like) against a pace model | 210 markets, $874k a day, spread 3c, fee rate 0.01. Next: day-ahead calibration of the bins, as trial 19 did for temperature | screening |
| 16 | Maker markout after the 2026-12-14 engine migration | The trial 2 method on two weeks of new tape | waiting: 2026-12-14 |
| 17 | Temperature bins with a forecast of our own | The board's weather category holds the most small steady winners of any: 74 of 399, median fill $10. Trial 19 says their edge is the choice of bins. Next: which public forecast, at which hour, do those choices follow | screening |

## In backtest

| # | Idea | What the screen found | Plan |
|---|---|---|---|
| 5 | The options rule on more coins | 729 target markets on coins other than Bitcoin and Ether, $527k a day, median spread 17c, fee rate mostly 0.01. Deribit lists option chains for SOL, XRP, HYPE, TRX and AVAX | The trial 13 method on executed prices, with the coins and cells fixed first |
| 10 | New series: monthly average GPU rental price | Four series listed since 2026-11-22, $300k to $460k a day each, 1c spreads, no fee. They settle on the monthly mean of a daily index whose history is public, so the part of the month already printed is known | Value each strike from the days printed so far and the index's own daily moves; compare with executed prices. The series are two weeks old, so the sample will be thin |

## In paper

| Strategy | Run | Since | Note |
|---|---|---|---|
| Option-implied value on crypto targets (trial 15) | `paper-trader / opt1` | 2026-12-01 | Decision 2026-12-09 |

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
| 18. Bundles bought below the product of their legs (from a post, 2026-12-05) | Bundles have no book: a market maker quotes each one in 400 ms. 550 leaderboard accounts lost $1.14M on $13.6M of them. 1.3% of buys were 2c under the product, and those lost 1.2c a share (t −0.3). The quoters' side made +0.1% on $12.6M. Trial 20, `reports/2026-12-05/bundles.txt` |
