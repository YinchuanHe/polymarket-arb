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

Status is one of: unscreened, screening, to backtest, dropped (with the reason), waiting (with what for).

| # | Idea | Screen | Status |
|---|---|---|---|
| 1 | Share-price and index "close above" markets against listed options | How many such markets, their volume, spread and fee | unscreened |
| 2 | Rate-decision markets against rate futures | Same | unscreened |
| 3 | Sports markets against a sharp bookmaker's line | Same, plus whether a free line history exists | unscreened |
| 4 | Gold, oil and currency targets against options | Same | unscreened |
| 5 | The options rule on more coins and strike families | Which coins have both target markets here and a listed option chain | unscreened |
| 6 | Hourly and daily crypto "up or down" against short-dated option value (not the 5-minute markets of trial 18) | Volume, fee, and whether the price already tracks spot minute by minute | unscreened |
| 7 | Consistency between families on one coin and date: "reach X by" can never be worth less than "close above X on" | Count of violations beyond the spread in the paper service's own logs | unscreened |
| 8 | Leaderboard sweep: where do accounts with real trading profit and small positions cluster | Trading profit before rewards, volume and market type for every ranked account | unscreened |
| 9 | Scheduled data releases (inflation, jobs): does the market lag the futures in the minutes after | Price path of ten past releases | unscreened |
| 10 | New market series in their first weeks | Calibration by week since launch for series listed in the last 60 days | unscreened |
| 11 | Quoting only in thin hours | Maker markout by hour of day from the trial 2 data | unscreened |
| 12 | Reward pools on their first days, before other makers arrive | Our reward share on day one against day seven, from the reward survey | unscreened |
| 13 | Counting markets (posts in a week, and the like) against a pace model | Day-ahead calibration of the bins, as trial 19 did for temperature | unscreened |
| 14 | Economic-print bins against published nowcasts | Number of markets, volume, and whether a nowcast history is public | unscreened |
| 15 | "Will X be said" markets against base rates from past transcripts | Calibration by price | unscreened |
| 16 | Maker markout after the 2026-12-14 engine migration | The trial 2 method on two weeks of new tape | waiting: 2026-12-14 |

## In backtest

None.

## In paper

| Strategy | Run | Since | Note |
|---|---|---|---|
| Option-implied value on crypto targets (trial 15) | `paper-trader / opt1` | 2026-12-01 | Decision 2026-12-09 |

## Dropped at the screen or parked

| Idea | Why |
|---|---|
| Temperature bins with our own forecast | Trial 19: the bins are priced right; the edge is the choice of bins. Trial 7: a public forecast is far worse than the market. Needs a better temperature model first |
| Copying a profitable maker | Its fills come from resting first in the queue; a copy rests behind it |
