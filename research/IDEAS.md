# Discovery backlog

Where new strategy ideas wait before they become a row in the [trial log](TRIALS.md). An idea here is a guess. It becomes a trial only when its test is written down first, as the [rules](README.md#rules-for-calling-something-a-result) require.

## How an idea moves

1. **Backlog** (this file): where it came from, what would make money, what could be tested.
2. **Trial** ([TRIALS.md](TRIALS.md)): plan first, then data. It passes on tradable prices, after costs, at t 3 or more, with the same sign in both halves, at a size $1,000 can trade.
3. **Pipeline**: the rule goes into `pmarb/strategy.py` with a backtest and a paper configuration, by pull request to `trading-pipeline`.
4. **Paper trial and promotion**: the version-pinned window and `pmarb.promotion`. Deployment is the operator's.
5. **Real money**: each tier's limits and the switch are the operator's.

## Sources

- Posts the owner sends.
- The leaderboard (`data-api.polymarket.com/v2/leaderboard`) and account totals (`/v2/user-stats`): accounts whose trading is profitable before rewards and rebates, at position sizes near ours. An account found this way is a survivor; it supplies a hypothesis, never evidence.
- Markets with a liquid outside price for the same event. The one strategy still alive, option-implied value on crypto targets, is of this kind.
- Changes on the exchange: new market series, fee and reward schedules, the matching-engine migration of 2026-12-14.

## Open

| # | Idea | Why it might pay | First test | Status |
|---|---|---|---|---|
| A | Outside-price value beyond crypto: share-price and index "close above" markets against listed options; rate-decision markets against futures; sports against a sharp bookmaker | It is the options strategy's logic in markets fewer people price with a model | List the Polymarket series that have a liquid outside price; for the largest, executed prices against the outside probability, as trial 13 did | Next |
| B | Leaderboard sweep: every account in the top ranks with positive trading profit before rewards and a median position under $100 | Today's method on one promoted account, run on all of them instead of on whichever one a post picks | Count how many such accounts exist and in which market types; study the type that recurs, not the single best account | Queued |
| C | The options rule on more coins and strike families already listed | More independent bets for the same rule; the paper run's profit so far is one Bitcoin fall | Same test as trial 13 on the wider set, with the set fixed before looking | Queued |
| D | Rerun the maker markout study after the 2026-12-14 engine migration | Fees, tick sizes or speed may change who loses to whom | The trial 2 method on two weeks of post-migration tape | Waits for 2026-12-14 |
| E | New market series in their first weeks | New products were mispriced when they launched | Calibration of each series listed in the last 60 days, by week since launch | Queued |

## Parked

| Idea | Why parked |
|---|---|
| Temperature bins with our own forecast | Trial 19: the bins are priced right; the edge is the choice of bins. Trial 7: a public forecast is far worse than the market. Needs a better temperature model first |
| Copying a profitable maker | Its fills come from resting first in the queue; a copy rests behind it |
